## Agent skills

### Issue tracker

Issues and specs live in GitHub Issues for `geromeandrew/unqueued`. Before working with tickets, see `docs/agents/issue-tracker.md`.

### Triage labels

Before triaging issues, see `docs/agents/triage-labels.md` for the five default label mappings.

### Domain docs

Unqueued uses a single-context layout. Before exploring the codebase, see `docs/agents/domain.md`.

## Explanations

Use ASD-STE100 Simplified Technical English for explanations to the user, including progress updates and final responses. Follow the writing rules and controlled dictionary in the [official specification](https://www.asd-ste100.org/assets/files/ASD-STE100_ISSUE9.pdf) as closely as practical.

- Use short sentences, active voice, and one idea per sentence. Give instructions as clear, ordered steps.
- Use simple, consistent words and concrete examples. Define a necessary technical term when the user may not know it.
- Use the project's glossary terms. Keep code, commands, paths, identifiers, quotations, and error messages exact.
- Keep the explanation accurate and complete. If strict compliance has not been checked against the official rules and dictionary, do not claim that the text is fully compliant.
- Apply this style to explanations, not to code or existing project content unless the user asks for it. Follow the user's explicit language or format requests.
