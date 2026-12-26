# Code navigation

This project has an `intelligraph` MCP server: a code index that is always current with the files on disk.
Use it before grep or reading whole files.

- `find <name or words>` — where something is defined (`path:start-end` and its signature)
- `show <symbol | path | path:start-end>` — read just that symbol or range; a bare path gives the file's outline
- `usages <symbol>` — every place it is used. Run it before you change or remove a symbol.
- `map [dir]` — layout of the project and of any other connected repositories
- `trace <from> [to]` — what a function calls, or how one symbol reaches another

Locations in results can be passed straight to `show` or to your file reader.
When `usages` says some uses are "not listed" (method names shared by several classes), grep for the rest.
If a tool finds nothing, fall back to grep rather than retrying the same query.
