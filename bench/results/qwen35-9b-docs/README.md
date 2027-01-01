# zustand

A small, fast and scalable bearbones state-management solution using simplified flux principles. Has a comfy API based on hooks, isn't boilerplatey or opinionated.

56 files (ts 23, tsx 13, jsx 8, js 8, md 4), 309 symbols. Generated from the code index; every location can be checked with `intelligraph show`.

## Architecture

This codebase implements Zustand, a lightweight state management library using simplified flux principles with hooks-based APIs. It is organized into four modules that handle core logic, middleware plugins, React-specific utilities, and vanilla JavaScript helpers.

- `src` contains the core state management logic and depends on `src/middleware`, `src/vanilla`, and `src/react`.
- `src/middleware` provides plugins for features like persistence and DevTools and depends on `src`.
- `src/react` offers a hook for optimizing state selector performance and depends on `src/vanilla`.
- `src/vanilla` supplies utility functions for object comparison and iterable checks with no internal dependencies.

*Written by `qwen3.5-9b` from the module list below and checked against it.*

## Packages

- `zustand` — `.`
- `demo` — `examples/demo`
- `starter` — `examples/starter`

## Modules

| Module | Files | Purpose |
|---|---:|---|
| [`src`](modules/src.md) | 6 | This module provides the core state management logic for the zustand library, offering APIs for React, vanilla JavaScript, and traditional equality-based comparisons. |
| [`src/middleware`](modules/src__middleware.md) | 7 | This module provides middleware plugins for the Zustand state manager to enable features like persistence, DevTools integration, Immer support, and Redux compatibility. |
| [`src/react`](modules/src__react.md) | 1 | This module provides a hook to perform shallow equality checks on state selectors, optimizing performance by returning the previous value if the selection has not changed. |
| [`src/vanilla`](modules/src__vanilla.md) | 1 | This module provides utility functions for comparing object values and checking iterable properties within the Zustand state management library. |

## Most-used symbols

| Symbol | Kind | Defined at | Used in | Notes |
|---|---|---|---:|---|
| `create` | function | `src/react.ts:63` | 12 files | Returns a store API that lets you read and update state. |
| `StateCreator` | type | `src/vanilla.ts:28` | 12 files |  |
| `StoreMutatorIdentifier` | type | `src/vanilla.ts:41` | 12 files |  |
| `StoreApi` | interface | `src/vanilla.ts:9` | 10 files |  |
| `createStore` | function | `src/vanilla.ts:99` | 9 files | Creates a store instance from a state creator function. |
| `persist` | const | `src/middleware/persist.ts:408` | 7 files | Stores state in localStorage and merges it with the current state on load. |
| `createJSONStorage` | function | `src/middleware/persist.ts:31` | 4 files | Wraps a storage getter to provide JSON read/write methods for persistence. |
| `Mutate` | type | `src/vanilla.ts:20` | 3 files |  |
| `shallow` | function | `src/vanilla/shallow.ts:48` | 3 files | Returns true if two values are identical or have the same prototype and equal enumerable own properties, otherwise false. |
| `subscribeWithSelector` | const | `src/middleware/subscribeWithSelector.ts:72` | 3 files | Allows subscribing to specific slices of state instead of the whole state. |
| `devtools` | const | `src/middleware/devtools.ts:562` | 3 files | Connects the store to the Redux DevTools extension for debugging actions. |
| `UseBoundStore` | type | `src/react.ts:39` | 2 files |  |
| `createWithEqualityFn` | function | `src/traditional.ts:82` | 2 files | Creates a store API using a custom equality function for state comparison. |
| `ExtractState` | type | `src/vanilla.ts:16` | 2 files |  |
| `immer` | const | `src/middleware/immer.ts:87` | 2 files | Enables immutable state updates by allowing direct mutation within a proxy. |
| `NamedSet` | type | `src/middleware/devtools.ts:151` | 2 files |  |
| `redux` | const | `src/middleware/redux.ts:50` | 2 files | Adds a dispatch function to the store API to send actions to the reducer. |
| `PersistOptions` | interface | `src/middleware/persist.ts:63` | 2 files |  |

## Main execution flows

- App → Counter → CodePreview → Details → Scene → CopyButton → SnippetLang …
- devtoolsImpl → extractConnectionInformation → findActionCreator → findCallerName → getActionCreatorObjects → getTrackedConnectionState → parse …
- useShallow → shallow → compareEntries → compareIterables → hasIterableEntries → isIterable
- persistImpl → createJSONStorage → hydrate → setItem → isPromiseLike → parse → toThenable …
- then → toThenable → isPromiseLike → toSyncThenable
- then → toThenable → isPromiseLike → toSyncThenable
