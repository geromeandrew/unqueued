from collections.abc import Callable
from dataclasses import dataclass

from app.ai.schemas import Classification
from app.client_setup import MAX_KNOWLEDGE_CHARS, ClientSetup

POLICY_SECTIONS = ("brand-and-tone", "escalation-rules")
SOURCE_PREFIXES = ("https://www.ibanez.com/", "https://www.hoshinogakki.co.jp/")


@dataclass(frozen=True)
class KnowledgeEntry:
    section: str
    evidence_id: str
    content: str
    source: str | None = None


class KnowledgeError(ValueError):
    """The published knowledge cannot support this decision."""


def approved_entry(section: str, title: str, content: str) -> KnowledgeEntry:
    if not title.strip() or not content.strip():
        raise KnowledgeError("invalid-knowledge")
    source = None
    if section not in POLICY_SECTIONS:
        content, separator, source = content.rpartition("\nSource: ")
        if not separator or not content.strip() or not source.startswith(SOURCE_PREFIXES) or any(
            char.isspace() for char in source
        ):
            raise KnowledgeError("invalid-knowledge")
    return KnowledgeEntry(section, f"{section}/{title}", content, source)


def retrieve(
    classification: Classification,
    get_section: Callable[[str], list[dict[str, str]]],
    *, get_sections: Callable[[tuple[str, ...]], dict[str, list[dict[str, str]]]] | None = None,
    setup: ClientSetup | None = None,
) -> list[KnowledgeEntry]:
    """Load the shop policies and the catalog or care facts needed for the reply."""
    section = classification.section
    catalog_compatibility = setup is None or setup.guitar_catalog_compatibility
    sections = (*POLICY_SECTIONS, section) if setup is None else (section,)
    if catalog_compatibility and section == "guitar-care" and classification.model_codes:
        sections += ("guitar-catalog",)
    requested = {code.strip().upper() for code in classification.model_codes if code.strip()}
    if "AZ ESSENTIALS" in requested:
        requested.remove("AZ ESSENTIALS")
        requested.add("AZES")
    snapshot = (
        get_sections(sections) if get_sections else {name: get_section(name) for name in sections}
    ) if setup is None else {
        name: [
            {"title": fact.title, "content": fact.content, "source": fact.source}
            for fact in setup.knowledge if fact.topic == name
        ] for name in sections
    }
    entries = []
    size = 0
    for name in sections:
        rows = snapshot.get(name, [])
        if not rows:
            raise KnowledgeError("knowledge-unavailable")
        if catalog_compatibility and name == "guitar-catalog" and requested:
            matched_rows = []
            matched_codes: set[str] = set()
            for row in rows:
                selectors = {row["title"].upper()}
                family_field = row["content"].partition(" | ")[0]
                if family_field.startswith("Family: "):
                    selectors.add(family_field.removeprefix("Family: ").strip().upper())
                if matches := selectors & requested:
                    matched_rows.append(row)
                    matched_codes.update(matches)
            if matched_codes != requested:
                raise KnowledgeError("unknown-model-code")
            rows = matched_rows
        for row in rows:
            if setup is None:
                entry = approved_entry(name, row["title"], row["content"])
            else:
                entry = KnowledgeEntry(name, f"{name}/{row['title']}", row["content"], row["source"])
            size += len(entry.evidence_id) + len(entry.content) + len(entry.source or "")
            if size > MAX_KNOWLEDGE_CHARS:
                raise KnowledgeError("knowledge-too-large")
            entries.append(entry)
    return entries
