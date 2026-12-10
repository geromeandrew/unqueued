from pathlib import Path

KNOWLEDGE_BASE_DIR = Path(__file__).resolve().parents[1] / "knowledge_base"
RETIRED_SECTIONS = ("paddle-boards", "shelving", "returns-and-warranty", "shipping")


def parse(path: Path) -> list[tuple[str, str, str]]:
    """Split a section file into one database row per second-level heading."""
    entries = []
    for block in path.read_text(encoding="utf-8").split("\n## ")[1:]:
        title, _, content = block.partition("\n")
        entries.append((path.stem, title.strip(), content.strip()))
    return entries


def main() -> None:
    from app import db
    from app.ai.knowledge import POLICY_SECTIONS, approved_entry

    paths = sorted(KNOWLEDGE_BASE_DIR.glob("*.md"))
    if not paths:
        raise FileNotFoundError(f"No Markdown files found in {KNOWLEDGE_BASE_DIR}")

    sections = [(path.stem, parse(path)) for path in paths]
    for section, entries in sections:
        if not entries or any(not title or not content for _, title, content in entries):
            raise ValueError(f"Empty knowledge-base section or entry: {section}")
    if not set(POLICY_SECTIONS) <= {section for section, _ in sections}:
        raise ValueError("Missing required policy sections")
    for _, entries in sections:
        for entry in entries:
            approved_entry(*entry)
    db.replace_knowledge_base(
        [entry for _, entries in sections for entry in entries],
        retired_sections=RETIRED_SECTIONS,
    )
    for section, entries in sections:
        print(f"{section}: {len(entries)} entries")


if __name__ == "__main__":
    main()
