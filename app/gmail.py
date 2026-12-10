from typing import Any
import base64
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import parseaddr
from hashlib import sha256
from html.parser import HTMLParser

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

from app.ai.rules import SHOP_NAME
from app.config import settings

SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]
PROCESSED_LABEL = "ai-processed"
ESCALATED_LABEL = "needs-human"


class Gmail:
    def __init__(self) -> None:
        creds = Credentials(
            token=None,
            refresh_token=settings.google_refresh_token,
            token_uri="https://oauth2.googleapis.com/token",
            client_id=settings.google_client_id,
            client_secret=settings.google_client_secret,
            scopes=SCOPES,
        )
        self.service = build("gmail", "v1", credentials=creds, cache_discovery=False)
        self.users = self.service.users()
        self.address = self.users.getProfile(userId="me").execute()["emailAddress"]
        self.label_ids = self._ensure_labels()

    def _ensure_labels(self) -> dict[str, str]:
        labels = self.users.labels().list(userId="me").execute().get("labels", [])
        ids = {label["name"]: label["id"] for label in labels}
        for name in (PROCESSED_LABEL, ESCALATED_LABEL):
            if name not in ids:
                label = self.users.labels().create(userId="me", body={"name": name}).execute()
                ids[name] = label["id"]
        return ids

    def list_new_message_ids(self, max_results: int = 10) -> list[str]:
        message_ids = []
        page_token = None
        while True:
            response = self.users.messages().list(
                userId="me",
                q=f"in:inbox -label:{PROCESSED_LABEL}",
                maxResults=max_results,
                pageToken=page_token,
            ).execute()
            message_ids.extend(message["id"] for message in response.get("messages", []))
            page_token = response.get("nextPageToken")
            if not page_token:
                return message_ids

    def get_message(self, message_id: str) -> dict[str, Any]:
        return self.users.messages().get(userId="me", id=message_id, format="full").execute()

    def get_thread(self, thread_id: str) -> dict[str, Any]:
        return self.users.threads().get(userId="me", id=thread_id, format="full").execute()

    def add_label(self, message_id: str, name: str) -> None:
        self.users.messages().modify(
            userId="me", id=message_id, body={"addLabelIds": [self.label_ids[name]]}
        ).execute()

    def is_escalated(self, thread: dict[str, Any]) -> bool:
        label_id = self.label_ids[ESCALATED_LABEL]
        return any(label_id in m.get("labelIds", []) for m in thread["messages"])

    def send_reply(
        self, message: dict[str, Any], body: str, *,
        reply_id: str | None = None, sender_name: str | None = None,
    ) -> dict[str, Any]:
        headers = get_headers(message)
        subject = headers.get("subject", "")
        reply = EmailMessage()
        reply["From"] = Address(display_name=sender_name or SHOP_NAME, addr_spec=self.address)
        reply["To"] = headers.get("reply-to") or headers["from"]
        reply["Subject"] = subject if subject.lower().startswith("re:") else f"Re: {subject}"
        reply["In-Reply-To"] = headers["message-id"]
        reply["References"] = f"{headers.get('references', '')} {headers['message-id']}".strip()
        if reply_id is not None:
            reply["Message-ID"] = reply_id
        reply.set_content(body)
        raw = base64.urlsafe_b64encode(reply.as_bytes()).decode()
        return self.users.messages().send(
            userId="me", body={"raw": raw, "threadId": message["threadId"]}
        ).execute()


def get_headers(message: dict[str, Any]) -> dict[str, str]:
    return {h["name"].lower(): h["value"] for h in message["payload"].get("headers", [])}


class EmailHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "blockquote"}:
            self.hidden += 1
        elif not self.hidden and tag in {"br", "p", "div", "li"}:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in {"script", "style", "blockquote"}:
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def get_body(message: dict[str, Any]) -> str:
    def find_text(part: dict[str, Any], mime_type: str) -> str:
        data = part.get("body", {}).get("data")
        if part.get("mimeType") == mime_type and data and not part.get("filename"):
            return base64.urlsafe_b64decode(data).decode("utf-8", errors="replace")
        for child in part.get("parts", []):
            if text := find_text(child, mime_type):
                return text
        return ""

    payload = message["payload"]
    if plain := find_text(payload, "text/plain"):
        return plain
    if html := find_text(payload, "text/html"):
        parser = EmailHTML()
        parser.feed(html)
        parser.close()
        if plain := "".join(parser.parts).strip():
            return plain
    return message.get("snippet", "")


def has_attachments(message: dict[str, Any]) -> bool:
    def walk(part: dict[str, Any]) -> bool:
        return bool(part.get("filename")) or any(walk(p) for p in part.get("parts", []))

    return walk(message["payload"])


def strip_quoted(text: str) -> str:
    """Drop the quoted earlier messages that mail clients add below a reply."""
    lines = []
    for line in text.splitlines():
        if line.startswith("On ") and line.rstrip().endswith("wrote:"):
            break
        if not line.startswith(">"):
            lines.append(line)
    return "\n".join(lines).strip()


def format_history(messages: list[dict[str, Any]], own_address: str) -> str:
    """Render prior messages without sending raw From headers to the model."""
    parts = []
    for message in messages:
        sender = parseaddr(get_headers(message).get("from", ""))[1]
        support = "SENT" in message.get("labelIds", []) or sender.lower() == own_address.lower()
        role = "Support" if support else "Customer"
        parts.append(f"{role}:\n{strip_quoted(get_body(message))}")
    return "\n\n".join(parts)


def automatic_reply_id(message_id: str, own_address: str) -> str:
    digest = sha256(message_id.encode("utf-8")).hexdigest()
    return f"<unqueued.{digest}@{own_address.rsplit('@', 1)[-1]}>"


def find_sent_reply(thread: dict[str, Any], reply_id: str) -> dict[str, Any] | None:
    return next(
        (
            message for message in thread["messages"]
            if "SENT" in message.get("labelIds", [])
            and get_headers(message).get("message-id") == reply_id
        ),
        None,
    )


def customer_thread_context(thread: dict[str, Any], message_id: str, own_address: str) -> tuple[str, bool]:
    from app.guards import skip_reason

    messages = thread["messages"]
    for index, item in enumerate(messages):
        if item.get("id") == message_id:
            break
    else:
        raise RuntimeError("Current message is missing from its Gmail thread")

    def from_customer_or_support(item: dict[str, Any]) -> bool:
        reason = skip_reason(item, get_headers(item), own_address)
        return reason is None or reason in {"sent by us", "from our own address"}

    history = format_history(
        [item for item in messages[:index] if from_customer_or_support(item)], own_address
    )
    newer = any(
        skip_reason(item, get_headers(item), own_address) is None for item in messages[index + 1:]
    )
    return history, newer
