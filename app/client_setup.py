from typing import Self
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, model_validator


class KnowledgeFact(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    topic: str
    title: str
    content: str
    source: str


class ClientSetup(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    business_name: str
    sender_name: str
    tone: str
    sign_off: str
    acknowledgements: dict[str, str]
    topics: dict[str, str]
    handoff_rules: dict[str, str]
    knowledge: list[KnowledgeFact]
    guidance: str = ""
    guitar_catalog_compatibility: bool = False

    @model_validator(mode="after")
    def validate_setup(self) -> Self:
        for label, value in (
            ("business_name", self.business_name),
            ("sender_name", self.sender_name),
            ("sign_off", self.sign_off),
        ):
            if not value or not value.isprintable() or len(value) > 150:
                raise ValueError(f"{label} must be a printable single line of at most 150 characters")
        if not self.tone or not self.topics or "en" not in self.acknowledgements:
            raise ValueError("Provide a tone, supported topics and an English acknowledgement")
        for values in (self.topics, self.handoff_rules, self.acknowledgements):
            if any(not key or not value.strip() for key, value in values.items()):
                raise ValueError("Topic, rule and acknowledgement keys and values must be nonempty")
        if any(not topic.isascii() or not topic.replace("-", "").isalnum()
               for topic in self.topics) or {
            "other", "brand-and-tone", "escalation-rules"
        } & self.topics.keys():
            raise ValueError("Use non-reserved ASCII topic IDs with letters, digits or hyphens")
        known = set()
        for fact in self.knowledge:
            if fact.topic not in self.topics or not fact.title or not fact.content:
                raise ValueError("A fact needs a supported topic, title and content")
            url = urlsplit(fact.source)
            if (url.scheme != "https" or not url.hostname or url.username is not None
                    or any(char.isspace() or not char.isprintable() for char in fact.source)):
                raise ValueError("A fact needs an approved HTTPS source URL")
            key = (fact.topic, fact.title)
            if key in known:
                raise ValueError("Fact titles must be unique within each topic")
            known.add(key)
        if self.topics.keys() != {topic for topic, _ in known}:
            raise ValueError("Every supported topic needs at least one approved fact")
        if self.guitar_catalog_compatibility and not {"guitar-catalog", "guitar-care"} <= self.topics.keys():
            raise ValueError("Guitar catalog compatibility requires both guitar topics")
        return self
