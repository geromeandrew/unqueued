from pathlib import Path

from app import db


KNOWLEDGE_BASE_DIR = Path(__file__).resolve().parents[1] / "knowledge_base"


def parse(path: Path) -> list[tuple[str, str, str]]:
    """Split a section file into one database row per second-level heading."""
    entries = []
    for block in path.read_text(encoding="utf-8").split("\n## ")[1:]:
        title, _, content = block.partition("\n")
        entries.append((path.stem, title.strip(), content.strip()))
    return entries


def main() -> None:
    paths = sorted(KNOWLEDGE_BASE_DIR.glob("*.md"))
    if not paths:
        raise FileNotFoundError(f"No Markdown files found in {KNOWLEDGE_BASE_DIR}")

    sections = [(path.stem, parse(path)) for path in paths]
    db.upsert_knowledge_base([entry for _, entries in sections for entry in entries])
    for section, entries in sections:
        print(f"{section}: {len(entries)} entries")


if __name__ == "__main__":
    main()
