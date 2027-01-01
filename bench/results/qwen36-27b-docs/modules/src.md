# `src`

This module provides the core API for creating state stores and binding them to React components.

## How it works

- `create` initializes a store using `createStore` and returns a hook that binds the store to React via `useStore`
- `createStore` manages state updates, listeners, and subscriptions in a framework-agnostic manner
- `createWithEqualityFn` allows custom equality checks to optimize re-renders in `useStoreWithEqualityFn`
- `middleware` extends store functionality with features like `devtools` and `subscribeWithSelector`
- `shallow` provides a utility for comparing state objects to prevent unnecessary updates

## Files

| File | Lines | Main symbols |
|---|---:|---|
| `index.ts` | 3 |  |
| `middleware.ts` | 18 |  |
| `react.ts` | 65 | `create`, `UseBoundStore`, `useStore`, `ReadonlyStoreApi`, `identity`, `Create` |
| `shallow.ts` | 3 |  |
| `traditional.ts` | 89 | `createWithEqualityFn`, `useStoreWithEqualityFn`, `UseBoundStoreWithEqualityFn`, `ReadonlyStoreApi`, `identity`, `CreateWithEqualityFn` |
| `vanilla.ts` | 101 | `StateCreator`, `StoreMutatorIdentifier`, `StoreApi`, `createStore`, `Mutate`, `ExtractState` |

## Public API

- **`create`** (function) — `src/react.ts:63` — used in 12 files
  `export const create = (<T>(createState: StateCreator<T, [], []> | undefined) => createState ? createImpl(createState) : createImpl) as Crea…`
  Creates a Zustand store and binds it to a React hook for component usage.
- **`StateCreator`** (type) — `src/vanilla.ts:28` — used in 12 files
  `export type StateCreator< T, Mis extends [StoreMutatorIdentifier, unknown][] = [], Mos extends [StoreMutatorIdentifier, unknown][] = [], U…`
- **`StoreMutatorIdentifier`** (type) — `src/vanilla.ts:41` — used in 12 files
  `export type StoreMutatorIdentifier = keyof StoreMutators<unknown, unknown>`
- **`StoreApi`** (interface) — `src/vanilla.ts:9` — used in 10 files
  `export interface StoreApi<T>`
- **`createStore`** (function) — `src/vanilla.ts:99` — used in 9 files
  `export const createStore = ((createState) => createState ? createStoreImpl(createState) : createStoreImpl) as CreateStore`
  Initializes a state store with listeners and a setState function for updates.
- **`Mutate`** (type) — `src/vanilla.ts:20` — used in 3 files
  `export type Mutate<S, Ms> = number extends Ms['length' & keyof Ms] ? S : Ms extends [] ? S : Ms extends [[infer Mi, infer Ma], ...infer Mrs…`
- **`UseBoundStore`** (type) — `src/react.ts:39` — used in 2 files
  `export type UseBoundStore<S extends ReadonlyStoreApi<unknown>> =`
- **`createWithEqualityFn`** (function) — `src/traditional.ts:82` — used in 2 files
  `export const createWithEqualityFn = (<T>( createState: StateCreator<T, [], []> | undefined, defaultEqualityFn?: <U>(a: U, b: U) => boolean,…`
  Creates a store allowing a custom equality function to determine state changes.
- **`ExtractState`** (type) — `src/vanilla.ts:16` — used in 2 files
  `export type ExtractState<S> = S extends`
- **`useStore`** (function) — `src/react.ts:17` — used in 1 file
  `export function useStore<S extends ReadonlyStoreApi<unknown>>( api: S, ): ExtractState<S>`
  Subscribes a React component to a Zustand store slice using useSyncExternalStore.
- **`useStoreWithEqualityFn`** (function) — `src/traditional.ts:21` — used in 1 file
  `export function useStoreWithEqualityFn<S extends ReadonlyStoreApi<unknown>>( api: S, ): ExtractState<S>`
  Subscribes to a store slice using a custom equality function for updates.
- **`UseBoundStoreWithEqualityFn`** (type) — `src/traditional.ts:47` — used in 1 file
  `export type UseBoundStoreWithEqualityFn<S extends ReadonlyStoreApi<unknown>> =`
- **`StoreMutators`** (interface) — `src/vanilla.ts:40` — used in 1 file
  `export interface StoreMutators<S, A>`

## Depends on

- [`src/middleware`](src__middleware.md) (6 imports)
- [`src/vanilla`](src__vanilla.md) (1 import)
- [`src/react`](src__react.md) (1 import)
- external: `react`, `use-sync-external-store/shim/with-selector`

## Used by

- [`tests`](tests.md) (34 imports)
- [`src/middleware`](src__middleware.md) (7 imports)
- [`tests/vanilla`](tests__vanilla.md) (5 imports)
- [`examples/starter/src`](examples__starter__src.md) (1 import)
- [`examples/demo/src`](examples__demo__src.md) (1 import)
- [`examples/demo/src/components`](examples__demo__src__components.md) (1 import)

---

*Structure and locations come from the code index. The description, “How it works” and undocumented API lines were written by `qwen3.6-27b` from this module's listing; statements naming code outside the listing were removed.*
