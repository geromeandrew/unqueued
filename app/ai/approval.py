import re

from app.ai.knowledge import KnowledgeEntry


def supported_catalog_reply(
    body: str, codes: list[str], entries: list[KnowledgeEntry], cited_ids: list[str]
) -> bool:
    """Require model coverage and check recognizable bridge-type statements."""
    cited = set(cited_ids)
    catalog = {
        entry.evidence_id.split("/", 1)[1].upper(): entry
        for entry in entries if entry.section == "guitar-catalog"
    }
    required = {code.strip().upper() for code in codes if code.strip()}
    upper_body = body.upper()
    for code, entry in catalog.items():
        mention = rf"(?<![\w-]){re.escape(code)}(?![\w-])"
        mentioned = re.search(mention, upper_body)
        if (code in required or mentioned) and entry.evidence_id not in cited:
            return False
        if not mentioned:
            continue
        bridge = re.search(r"Bridge type: ([^|]+)", entry.content)
        if not bridge:
            continue
        expected = bridge.group(1).strip().lower().split()[0]
        for clause in re.split(r"[.!?;\n]|\b(?:while|whereas)\b", body, flags=re.IGNORECASE):
            models = [
                model for model in catalog
                if re.search(rf"(?<![\w-]){re.escape(model)}(?![\w-])", clause.upper())
            ]
            if models != [code]:
                continue
            stated = re.findall(r"\b(fixed) bridge\b|(?<!non-)\b(tremolo)\b", clause, re.IGNORECASE)
            if any((fixed or tremolo).lower() != expected for fixed, tremolo in stated):
                return False
    return True
