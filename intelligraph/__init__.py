"""Intelligraph — token-lean code intelligence for coding agents.

One index per repository. The built-in reader (TypeScript/JavaScript/Python, standard library only)
is the base, and sources add to it (see `sources.py`):

  ng        Angular templates: where components, directives and pipes are used
  crg       a code-review-graph database, if one is available
  graphify  a graphify graph.json, if one is available
  facts     JSON facts files written by any other tool
  ...       your own, as a file in <INTELLIGRAPH_HOME>/sources/

Any number of repositories can be served by one MCP server; imports that
cross repository boundaries are linked so usages can be followed between them.
"""

__version__ = "2.3.0"
