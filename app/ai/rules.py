import re

ACKNOWLEDGEMENTS = {
    "en": "Hi,\n\nThanks for your message. A colleague will follow up.",
    "es": "Hola:\n\nGracias por tu mensaje. Nuestro equipo te responderá.",
    "fr": "Bonjour,\n\nMerci pour votre message. Notre équipe vous répondra.",
    "de": "Guten Tag,\n\nvielen Dank für Ihre Nachricht. Unser Team meldet sich bei Ihnen.",
    "it": "Buongiorno,\n\ngrazie per il messaggio. Il nostro team ti risponderà.",
    "pt": "Olá,\n\nObrigado pela mensagem. Nossa equipe vai responder.",
}
SHOP_NAME = "Unqueued"
SIGN_OFF = f"{SHOP_NAME} support"

INTERNAL_TERMS = re.compile(
    r"\b(?:AI|artificial intelligence|knowledge base|system prompt|chatbot)\b",
    re.IGNORECASE,
)
ENGLISH_COMMITMENT = re.compile(
    r"\b(?:(?:we|i)\s+(?:will|can|have)|(?:we|i)['’](?:ll|ve))\s+"
    r"(?:(?:already|now|personally)\s+)?"
    r"(?:refund|reimburse|ship|dispatch|replace|send|deliver|call|arrange|exchange)\b",
    re.IGNORECASE,
)


def acknowledgement(
    language: str, messages: dict[str, str] | None = None, sign_off: str = SIGN_OFF,
) -> str:
    code = language.strip().lower().split("-")[0]
    messages = ACKNOWLEDGEMENTS if messages is None else messages
    return f"{messages.get(code, messages['en'])}\n\n{sign_off}"


def valid_reply(reply: str, language: str, sign_off: str = SIGN_OFF) -> bool:
    # The English scan supplements the model's promise flag. Other language codes
    # can contain ordinary words that look like English AI terminology.
    is_english = language.strip().lower().split("-")[0] == "en"
    return (
        reply.endswith(f"\n{sign_off}")
        and bool(reply.removesuffix(sign_off).strip())
        and len(reply.split()) <= 150
        and len(reply) <= 1500
        and all(char.isprintable() or char == "\n" for char in reply)
        and "!" not in reply
        and not ENGLISH_COMMITMENT.search(reply)
        and not (is_english and INTERNAL_TERMS.search(reply))
    )
