from collections.abc import Callable
from dataclasses import dataclass

from app.ai.schemas import Classification

POLICY_SECTIONS = ("brand-and-tone", "escalation-rules")
MAX_KNOWLEDGE_CHARS = 64_000
SOURCE_PREFIXES = ("https://www.ibanez.com/", "https://www.hoshinogakki.co.jp/")


@dataclass(frozen=True)
class KnowledgeEntry:
    section: str
    evidence_id: str
    content: str
    source: str | None = None


def retrieve(
    classification: Classification, get_section: Callable[[str], list[dict[str, str]]]
) -> list[KnowledgeEntry]:
    """Load the shop policies and the catalog or care facts needed for the reply."""
    section = classification.section
    sections = (*POLICY_SECTIONS, section)
    if section == "guitar-care" and classification.model_codes:
        sections += ("guitar-catalog",)
    requested = {code.strip().upper() for code in classification.model_codes}
    entries = []
    size = 0
    for name in sections:
        rows = [row for row in get_section(name) if row["title"].strip() and row["content"].strip()]
        if name == "guitar-catalog" and requested:
            matches = [row for row in rows if row["title"].upper() in requested]
            if len(matches) == len(requested):
                rows = matches
        if not rows:
            return []
        for row in rows:
            evidence_id = f"{name}/{row['title']}"
            content = row["content"]
            source = None
            if name not in POLICY_SECTIONS:
                content, separator, url = content.rpartition("\nSource: ")
                if not separator or not url.startswith(SOURCE_PREFIXES) or any(
                    char.isspace() for char in url
                ):
                    return []
                source = url
            size += len(evidence_id) + len(content) + len(source or "")
            if size > MAX_KNOWLEDGE_CHARS:
                return []
            entries.append(KnowledgeEntry(name, evidence_id, content, source))
    return entries
