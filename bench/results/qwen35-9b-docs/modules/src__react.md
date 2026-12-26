# `src/react`

This module provides a hook to perform shallow equality checks on state selectors, optimizing performance by returning the previous value if the selection has not changed.

## How it works

- It accepts a selector function that extracts a value from the state.
- It uses a React ref to store the previous selection result.
- It compares the current selection against the previous one using the `shallow` function from `src/vanilla`.
- It returns the previous value if they are equal, otherwise it updates the ref and returns the new value.

## Files

| File | Lines | Main symbols |
|---|---:|---|
| `shallow.ts` | 13 | `useShallow` |

## Public API

- **`useShallow`** (function) — `src/react/shallow.ts:4` — used in 1 file
  `export function useShallow<S, U>(selector: (state: S) => U): (state: S) => U`
  Returns a selector that only updates when its output differs shallowly from the previous result.

## Depends on

- [`src/vanilla`](src__vanilla.md) (1 import)
- external: `react`

## Used by

- [`src`](src.md) (1 import)

---

*Structure and locations come from the code index. The description, “How it works” and undocumented API lines were written by `qwen3.5-9b` from this module's listing; statements naming code outside the listing were removed.*
