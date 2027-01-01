"""Set-up for the coding agents that launch the MCP server.

opencode's stock agent sends about 7,800 tokens of instructions and tool
descriptions with every request (opencode 1.19 with this server attached,
counted with Qwen's tokenizer) — nearly half of a 16k context window before the
user has typed anything.  `LEAN_AGENT` is an opencode agent with a short prompt
and only the tools a small model can use well; the same request is about 3,900
tokens with it.
"""

from __future__ import annotations

import json
import os

LEAN_PROMPT = """\
You are a coding assistant working in the user's repository. Be brief and exact.

Finding and reading code: use the intelligraph tools first.
- intelligraph_find: where a function, class, type or file is. Give it a name or a few plain words.
- intelligraph_show: read one symbol, or path:start-end. Do not read whole files.
- intelligraph_usages: every place a symbol is used. Run it before you change, rename or delete anything.
- intelligraph_map: layout of the project. With path `areas`: its parts by feature, for when you have no name.
- intelligraph_trace: what a function calls.
Use grep only when these find nothing.

Rules:
- Call one tool, wait for the result, then decide the next step.
- Never guess a path or line number. Copy them from tool results.
- As soon as the results answer the question, stop calling tools and answer in a few lines, citing path:line.

Editing:
- Never read a whole file. Before editing, read only the lines you will change: call read with offset (the line number from the tool result, minus 5) and limit 40.
- To rename something inside a file, call edit once with oldString = the old name, newString = the new name and replaceAll = true.
- Change only what was asked, then say what you changed.
"""

# tools a small model rarely uses well, and whose descriptions cost ~2,400 tokens per request
_LEAN_DENY = ("task", "todowrite", "skill", "webfetch", "websearch", "glob")

LEAN_AGENT = {
    "description": "Short instructions and few tools, for models with a small context window",
    "mode": "primary",
    "prompt": LEAN_PROMPT,
    "permission": {name: "deny" for name in _LEAN_DENY},
}


def opencode_settings(serve_cmd: list[str], lean: bool = True, default: bool = False) -> dict:
    """The opencode.json entries for this tool."""
    cfg: dict = {"mcp": {"intelligraph": {"type": "local", "command": serve_cmd, "enabled": True}}}
    if lean:
        cfg["agent"] = {"lean": json.loads(json.dumps(LEAN_AGENT))}
        if default:
            cfg["default_agent"] = "lean"
    return cfg


def write_opencode(project_root: str, serve_cmd: list[str], default: bool = False) -> str:
    """Add the MCP server and the lean agent to the project's opencode.json, keeping everything else in it."""
    path = os.path.join(project_root, "opencode.json")
    cfg: dict = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8-sig") as f:
            cfg = json.load(f)              # a file that does not parse is left alone: the caller reports it
        if not isinstance(cfg, dict):
            raise ValueError("opencode.json is not a JSON object")
    cfg.setdefault("$schema", "https://opencode.ai/config.json")
    for key, value in opencode_settings(serve_cmd, default=default).items():
        if isinstance(value, dict):
            cfg.setdefault(key, {}).update(value)
        else:
            cfg[key] = value
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
        f.write("\n")
    return path
