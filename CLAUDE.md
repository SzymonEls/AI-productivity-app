# AI productivity app

- Every new feature, and every change to one, also goes into the MCP server Claude uses
  ([app/mcp/tools.py](app/mcp/tools.py)): Claude must be able to see and change whatever the user
  can in the app. Add tests for it in [tests/test_mcp.py](tests/test_mcp.py).
- Before finishing a change, go through [docs/CHANGE-CHECKLIST.md](docs/CHANGE-CHECKLIST.md).
