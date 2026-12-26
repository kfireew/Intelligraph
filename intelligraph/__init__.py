"""Intelligraph — token-lean code intelligence for coding agents.

One index per repository, built from up to three layers:

  scan      built-in source scanner (TypeScript/JavaScript/Python), stdlib only
  crg       a code-review-graph SQLite database, if one is available
  graphify  a graphify graph.json, if one is available

Any number of repositories can be served by one MCP server; imports that
cross repository boundaries are linked so usages can be followed between them.
"""

__version__ = "2.0.0"
