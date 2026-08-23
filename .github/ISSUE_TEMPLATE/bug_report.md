---
name: Bug report
about: Something behaves differently from what the docs say
title: ''
labels: bug
assignees: ''
---

**What happened**

**What you expected instead**

**Steps to reproduce**

1.
2.

**MCP SDK version**

Output of `pip show mcp | grep -i version`. Tripwire pins `mcp>=1.29,<2`; the
2.x SDK removed `mcp.server.fastmcp` and will fail in ways that look unrelated.

**Target server command**

The exact `--target` string you passed, e.g.
`python examples/vulnerable-mcp-server/server.py`.

**Environment**

- Python version (`python --version`) — 3.12.x is required
- OS

**Logs**

Tripwire logs to stderr. Paste the relevant lines; redact any API key.
