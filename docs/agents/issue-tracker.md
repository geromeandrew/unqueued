# Issue tracker

Use GitHub Issues for specs and implementation tickets. Pass `--repo geromeandrew/unqueued` to `gh issue` commands to target this repository.

## Issues

- Publish a spec or ticket with `gh issue create --title "<title>" --body-file <path>`.
- Fetch a ticket with `gh issue view <number> --json number,title,body,labels,comments`.
- List tickets with `gh issue list` and the relevant `--state` and `--label` filters.
- Link a child issue with `gh issue create --parent <parent> ...` or `gh issue edit <parent> --add-sub-issue <child>`. If sub-issues are unavailable, add the child to the parent's task list and put `Part of #<parent>` in the child body.
- Record dependencies with `gh issue create --blocked-by <blocker> ...` or `gh issue edit <child> --add-blocked-by <blocker>`. If native dependencies are unavailable, put a `Blocked by: #<number>` line in the child body. A ticket is ready to start once every blocker is closed.
- Apply or remove triage labels with `gh issue edit <number> --add-label <label>` or `--remove-label <label>`. See `triage-labels.md` for the mappings.
- Post comments with `gh issue comment <number> --body-file <path>`. When closing an issue, post the explanation first and then run `gh issue close <number>`.

## Pull requests as a triage surface

**PRs as a request surface: no.**

If this flag is set to `yes`, triage external pull requests with `gh pr list`, `gh pr view`, and `gh pr diff`. Use `gh pr comment`, `gh pr edit`, and `gh pr close` to apply the same workflow as for issues. GitHub shares issue and pull request numbers. Check `gh pr view <number>` first when the type is unclear.

## Wayfinding

- Use one issue labeled `wayfinder:map` for the map. Link each ticket as a child issue and label it `wayfinder:<type>`, where the type is `research`, `prototype`, `grilling`, or `task`.
- Choose the first open, unassigned child in map order whose blockers are all closed. Claim it with `gh issue edit <number> --add-assignee @me` before starting work.
- To resolve a ticket, post the answer as a comment, close the issue, and add a short summary and link to the map's Decisions-so-far.
