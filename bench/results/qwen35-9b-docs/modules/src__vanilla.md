# `src/vanilla`

This module provides utility functions for comparing object values and checking iterable properties within the Zustand state management library.

## How it works

- The `shallow` function compares two values to determine if they are strictly equal or have identical enumerable own properties.
- It returns `true` immediately if values are the same reference via `Object.is`.
- It returns `false` if either value is not an object or is `null`.
- Additional exported functions include `isIterable`, `hasIterableEntries`, `compareEntries`, and `compareIterables`.
- The `shallow` function is imported and used by both the main `src` module and `src/react`.

## Files

| File | Lines | Main symbols |
|---|---:|---|
| `shallow.ts` | 75 | `shallow`, `isIterable`, `hasIterableEntries`, `compareEntries`, `compareIterables` |

## Public API

- **`shallow`** (function) — `src/vanilla/shallow.ts:48` — used in 3 files
  `export function shallow<T>(valueA: T, valueB: T): boolean`
  Returns true if two values are identical or have the same prototype and equal enumerable own properties, otherwise false.

## Used by

- [`src`](src.md) (1 import)
- [`src/react`](src__react.md) (1 import)

---

*Structure and locations come from the code index. The description, “How it works” and undocumented API lines were written by `qwen3.5-9b` from this module's listing; statements naming code outside the listing were removed.*
