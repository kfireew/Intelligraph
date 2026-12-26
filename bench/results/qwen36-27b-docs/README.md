# zustand

A small, fast and scalable bearbones state-management solution using simplified flux principles. Has a comfy API based on hooks, isn't boilerplatey or opinionated.

56 files (ts 23, tsx 13, jsx 8, js 8, md 4), 309 symbols. Generated from the code index; every location can be checked with `intelligraph show`.

## Architecture

The codebase implements a lightweight state management solution for React applications using simplified flux principles. It is divided into a core module for store creation and a middleware module for extending store capabilities.

- `src` provides the core API for creating state stores and binding them to React components
- `src/middleware` provides middleware functions that extend store capabilities with features like persistence, devtools integration, and immutable state updates
- `src/middleware` imports from `src`
- `src` imports from `src/middleware`

*Written by `qwen3.6-27b` from the module list below and checked against it.*

## Packages

- `zustand` — `.`
- `demo` — `examples/demo`
- `starter` — `examples/starter`

## Modules

| Module | Files | Purpose |
|---|---:|---|
| [`src`](modules/src.md) | 6 | This module provides the core API for creating state stores and binding them to React components. |
| [`src/middleware`](modules/src__middleware.md) | 7 | This module provides middleware functions that extend store capabilities with features like persistence, devtools integration, and immutable state updates. |

## Most-used symbols

| Symbol | Kind | Defined at | Used in | Notes |
|---|---|---|---:|---|
| `create` | function | `src/react.ts:63` | 12 files | Creates a Zustand store and binds it to a React hook for component usage. |
| `StateCreator` | type | `src/vanilla.ts:28` | 12 files |  |
| `StoreMutatorIdentifier` | type | `src/vanilla.ts:41` | 12 files |  |
| `StoreApi` | interface | `src/vanilla.ts:9` | 10 files |  |
| `createStore` | function | `src/vanilla.ts:99` | 9 files | Initializes a state store with listeners and a setState function for updates. |
| `persist` | const | `src/middleware/persist.ts:408` | 7 files | Saves state to local storage and merges it with current state on hydration. |
| `createJSONStorage` | function | `src/middleware/persist.ts:31` | 4 files | Creates a storage adapter that serializes data to JSON for persistence. |
| `Mutate` | type | `src/vanilla.ts:20` | 3 files |  |
| `shallow` | function | `src/vanilla/shallow.ts:48` | 3 files |  |
| `subscribeWithSelector` | const | `src/middleware/subscribeWithSelector.ts:72` | 3 files | Allows subscribing to specific state slices instead of the whole store. |
| `devtools` | const | `src/middleware/devtools.ts:562` | 3 files | Connects the store to Redux DevTools for debugging and time-travel capabilities. |
| `UseBoundStore` | type | `src/react.ts:39` | 2 files |  |
| `createWithEqualityFn` | function | `src/traditional.ts:82` | 2 files | Creates a store allowing a custom equality function to determine state changes. |
| `ExtractState` | type | `src/vanilla.ts:16` | 2 files |  |
| `immer` | const | `src/middleware/immer.ts:87` | 2 files | Enables immutable state updates using draft objects and the immer library. |
| `NamedSet` | type | `src/middleware/devtools.ts:151` | 2 files |  |
| `redux` | const | `src/middleware/redux.ts:50` | 2 files | Adds a dispatch method to the store for handling actions like Redux. |
| `PersistOptions` | interface | `src/middleware/persist.ts:63` | 2 files |  |

## Main execution flows

- App → Counter → CodePreview → Details → Scene → CopyButton → SnippetLang …
- devtoolsImpl → extractConnectionInformation → findActionCreator → findCallerName → getActionCreatorObjects → getTrackedConnectionState → parse …
- useShallow → shallow → compareEntries → compareIterables → hasIterableEntries → isIterable
- persistImpl → createJSONStorage → hydrate → setItem → isPromiseLike → parse → toThenable …
- then → toThenable → isPromiseLike → toSyncThenable
- then → toThenable → isPromiseLike → toSyncThenable
