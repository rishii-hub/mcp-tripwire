**What this changes**

**Why**

**Related issue**

Closes #

**Checklist**

- [ ] `ruff check .` passes
- [ ] `pytest tests/ -v` passes
- [ ] No `print()` added inside `mcp_tripwire/` — stdout is the MCP protocol
      channel and a stray write hangs the client silently
- [ ] Commit messages follow Conventional Commits
- [ ] If this changes a number in `README.md` or `docs/scorecards/`, it is
      called out above
