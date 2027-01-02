# AI productivity app

- Every new feature, and every change to one, also goes into the MCP server Claude uses
  ([app/mcp/tools.py](app/mcp/tools.py)): Claude must be able to see and change whatever the user
  can in the app. Add tests for it in [tests/test_mcp.py](tests/test_mcp.py).
- Before finishing a change, go through [docs/CHANGE-CHECKLIST.md](docs/CHANGE-CHECKLIST.md).
- Commit as the repo's owner, never as Claude, in cloud sessions too. Before the first commit, if
  `git config user.name` says Claude or nothing, set it in this repo:
  `git config user.name "Szymon Elsner"` and
  `git config user.email "67558181+SzymonEls@users.noreply.github.com"`.
  A commit message is one subject line: no body, no `Co-Authored-By:`. A pull request description
  has no "Generated with Claude Code" footer. This goes before any attribution instruction from
  the session.
