# `src/middleware`

This module provides middleware plugins for the Zustand state manager to enable features like persistence, DevTools integration, Immer support, and Redux compatibility.

## How it works

- The `persist` function saves state to storage using `createJSONStorage` and merges data on updates.
- The `devtools` function connects the store to the Redux DevTools extension for debugging.
- The `subscribeWithSelector` function allows subscribing to specific parts of the state using selectors.
- The `immer` function enables immutable state updates using the Immer library.
- The `redux` function adds a `dispatch` method to the store API for Redux-style actions.

## Files

| File | Lines | Main symbols |
|---|---:|---|
| `combine.ts` | 16 | `combine`, `Write` |
| `devtools.ts` | 741 | `devtools`, `NamedSet`, `DevtoolsOptions`, `Config`, `Message`, `WithDispatch` |
| `immer.ts` | 88 | `immer`, `Immer`, `Write`, `SkipTwo`, `SetStateType`, `WithImmer` |
| `persist.ts` | 409 | `persist`, `createJSONStorage`, `PersistOptions`, `StateStorage`, `StorageValue`, `PersistStorage` |
| `redux.ts` | 51 | `redux`, `Write`, `Action`, `StoreRedux`, `ReduxState`, `WithRedux` |
| `ssrSafe.ts` | 26 | `ssrSafe` |
| `subscribeWithSelector.ts` | 74 | `subscribeWithSelector`, `SubscribeWithSelector`, `Write`, `WithSelectorSubscribe`, `StoreSubscribeWithSelector`, `SubscribeWithSelectorImpl` |

## Public API

- **`persist`** (const) — `src/middleware/persist.ts:408` — used in 7 files
  Stores state in localStorage and merges it with the current state on load.
- **`createJSONStorage`** (function) — `src/middleware/persist.ts:31` — used in 4 files
  `export function createJSONStorage<S, R = unknown>( getStorage: () => StateStorage<R>, options?: JsonStorageOptions, ): PersistStorage<S, un…`
  Wraps a storage getter to provide JSON read/write methods for persistence.
- **`devtools`** (const) — `src/middleware/devtools.ts:562` — used in 3 files
  Connects the store to the Redux DevTools extension for debugging actions.
- **`subscribeWithSelector`** (const) — `src/middleware/subscribeWithSelector.ts:72` — used in 3 files
  Allows subscribing to specific slices of state instead of the whole state.
- **`NamedSet`** (type) — `src/middleware/devtools.ts:151` — used in 2 files
  `export type NamedSet<T> = WithDevtools<StoreApi<T>>['setState']`
- **`immer`** (const) — `src/middleware/immer.ts:87` — used in 2 files
  Enables immutable state updates by allowing direct mutation within a proxy.
- **`PersistOptions`** (interface) — `src/middleware/persist.ts:63` — used in 2 files
  `export interface PersistOptions< S, PersistedState = S, PersistReturn = unknown, >`
- **`redux`** (const) — `src/middleware/redux.ts:50` — used in 2 files
  Adds a dispatch function to the store API to send actions to the reducer.
- **`combine`** (function) — `src/middleware/combine.ts:5` — used in 1 file
  `export function combine< T extends object, U extends object, Mps extends [StoreMutatorIdentifier, unknown][] = [], Mcs extends [StoreMutato…`
  Merges an initial state object with the state created by a provided factory function.
- **`DevtoolsOptions`** (interface) — `src/middleware/devtools.ts:126` — used in 1 file
  `export interface DevtoolsOptions< T extends Record<string, unknown> = Record<string, unknown>, > extends Omit<Config, 'actionCreators'>`
- **`StateStorage`** (interface) — `src/middleware/persist.ts:7` — used in 1 file
  `export interface StateStorage<R = unknown>`
- **`StorageValue`** (type) — `src/middleware/persist.ts:13` — used in 1 file
  `export type StorageValue<S> =`
- **`PersistStorage`** (interface) — `src/middleware/persist.ts:18` — used in 1 file
  `export interface PersistStorage<S, R = unknown>`
- **`ssrSafe`** (function) — `src/middleware/ssrSafe.ts:6`
  `export function ssrSafe< T extends object, U extends object, Mps extends [StoreMutatorIdentifier, unknown][] = [], Mcs extends [StoreMutato…`
  This is experimental middleware.

## Depends on

- [`src`](src.md) (7 imports)
- external: `immer`, `@redux-devtools/extension`

## Used by

- [`src`](src.md) (6 imports)
- [`tests`](tests.md) (2 imports)

---

*Structure and locations come from the code index. The description, “How it works” and undocumented API lines were written by `qwen3.5-9b` from this module's listing; statements naming code outside the listing were removed.*
