import textwrap

from intelligraph import scan_js, scan_md, scan_py


def js(src, lang="ts"):
    return scan_js.scan(textwrap.dedent(src).lstrip("\n"), lang)


def by_name(sc):
    return {(f"{s.parent}.{s.name}" if s.parent else s.name): s for s in sc.symbols}


def test_function_declarations_and_ranges():
    sc = js("""
        export function plain(a: number) {
          return a
        }

        export async function* gen() {
          yield 1
        }

        const arrow = (x: number): number =>
          x * 2

        const curried =
          <T,>(fn: (i: T) => T) =>
          (input: T) => {
            return fn(input)
          }

        export const multi = (
          a: number,
          b: number,
        ) => {
          return a + b
        }
    """)
    s = by_name(sc)
    assert (s["plain"].kind, s["plain"].line, s["plain"].end) == ("function", 1, 3)
    assert s["gen"].kind == "function"
    assert (s["arrow"].kind, s["arrow"].line, s["arrow"].end) == ("function", 9, 10)
    assert (s["curried"].line, s["curried"].end) == (12, 16)
    assert (s["multi"].kind, s["multi"].line, s["multi"].end) == ("function", 18, 23)
    assert s["plain"].exported and not s["arrow"].exported


def test_class_members_including_arrow_properties():
    sc = js("""
        export class Toolbar extends Base<Props> {
          private items: Kind[] = []
          static count = 0

          constructor(private readonly host: Host) {
            super()
          }

          add(kind: Kind) {
            this.items.push(kind)
          }

          setActive = (
            tool: { type: Kind },
            opts: { keep?: boolean } = {},
          ) => {
            return tool
          }

          private async load<T>(id: string): Promise<T> {
            return fetch(id)
          }
        }
    """)
    s = by_name(sc)
    assert (s["Toolbar"].kind, s["Toolbar"].line, s["Toolbar"].end) == ("class", 1, 23)
    assert s["Toolbar.add"].kind == "method" and (s["Toolbar.add"].line, s["Toolbar.add"].end) == (9, 11)
    assert s["Toolbar.setActive"].kind == "method"
    assert (s["Toolbar.setActive"].line, s["Toolbar.setActive"].end) == (13, 18)
    assert s["Toolbar.load"].kind == "method"
    assert s["Toolbar.items"].kind == "prop"


def test_types_interfaces_enums():
    sc = js("""
        export interface Options<
          S,
          R = unknown,
        > {
          name: string
          retry?: number
        }

        export type Tool =
          | "select"
          | "erase"

        export enum Color { Red = 'r', Green = 'g' }

        export const enum Mode {
          A,
          B,
        }

        export const LABELS = {
          select: 'Select',
          erase: 'Erase',
        } as const
    """)
    s = by_name(sc)
    assert s["Options"].kind == "interface" and s["Options"].end == 7
    assert "Options.name" in s and "Options.S" not in s        # generic params are not members
    assert (s["Tool"].kind, s["Tool"].line, s["Tool"].end) == ("type", 9, 11)
    assert s["Color"].kind == "enum" and s["Mode"].kind == "enum"
    assert s["Mode.A"].kind == "member"
    assert s["LABELS.select"].kind == "member"


def test_overloads_merge_into_one_symbol():
    sc = js("""
        export function point(x: number): P;
        export function point(x: number, y: number): P;
        export function point(x: number, y?: number): P {
          return [x, y ?? 0]
        }
    """)
    pts = [s for s in sc.symbols if s.name == "point"]
    assert len(pts) == 1 and (pts[0].line, pts[0].end) == (1, 5)


def test_imports_exports_and_reexports():
    sc = js("""
        import React, { useState, type FC } from 'react'
        import * as path from 'node:path'
        import type {
          A,
          B as Bee,
        } from './types'
        import './side-effect.css'
        export * from './kinds'
        export { area as surface } from './geometry'
        const lazy = require('./lazy')
        // import { fake } from 'commented-out'
        const s = "import { alsoFake } from 'in-a-string'"
        export default function App() {}
    """, "tsx")
    by_spec = {i.spec: i for i in sc.imports}
    assert set(by_spec) == {"react", "node:path", "./types", "./side-effect.css", "./kinds", "./geometry", "./lazy"}
    assert by_spec["react"].default == "React" and ("useState", "useState") in by_spec["react"].names
    assert ("FC", "FC") in by_spec["react"].names
    assert by_spec["node:path"].ns == "path"
    assert ("B", "Bee") in by_spec["./types"].names and (by_spec["./types"].line, by_spec["./types"].end) == (3, 6)
    assert by_spec["./kinds"].star and by_spec["./kinds"].reexport
    assert ("area", "surface") in by_spec["./geometry"].names
    assert sc.exports.get("default") == "App"


def test_strip_code_keeps_offsets_and_template_expressions():
    src = "const a = `x ${call(1)} y` // trailing\nconst b = 'str' /* c */ + re\n"
    out = scan_js.strip_code(src)
    assert len(out) == len(src) and out.count("\n") == src.count("\n")
    assert "call(1)" in out and "trailing" not in out and "str" not in out


def test_python_symbols_imports_and_all():
    sc = scan_py.scan(textwrap.dedent('''
        """Module doc."""
        import os.path
        import numpy as np
        from .pricing import (
            total_price,
            TAX_RATE as RATE,
        )

        __all__ = ["Cart"]

        LIMIT = 10


        class Cart(Base):
            """Items to buy."""

            def add(self, name, price=0):
                self.items.append(name)

            @property
            def total(self):
                return total_price(self.items)


        async def helper(x):
            return x

        def _private():
            pass
    ''').lstrip("\n"), "py")
    s = by_name(sc)
    assert (s["Cart"].kind, s["Cart"].line, s["Cart"].end) == ("class", 14, 22)
    assert s["Cart.add"].kind == "method" and s["Cart.total"].kind == "method"
    assert s["Cart"].doc.startswith("Items to buy")
    assert s["helper"].kind == "function" and "LIMIT" in s
    assert sc.exports == {"Cart": "Cart"}
    specs = {(i.spec, i.ns) for i in sc.imports}
    assert ("os", "os") in specs and ("numpy", "np") in specs
    frm = [i for i in sc.imports if i.spec == ".pricing"][0]
    assert ("TAX_RATE", "RATE") in frm.names and (frm.line, frm.end) == (4, 7)


def test_markdown_sections():
    sc = scan_md.scan("# Title\n\nIntro text.\n\n## Install\n\nRun it.\n\n```\n# not a heading\n```\n\n## Usage\n\nUse it.\n")
    names = [(s.name, s.line, s.end) for s in sc.symbols]
    assert names == [("Title", 1, 15), ("Install", 5, 11), ("Usage", 13, 15)]
    assert sc.symbols[1].doc == "Run it."


def test_class_whose_generic_arguments_span_lines_keeps_its_members():
    src = textwrap.dedent("""
        export class DemoBoundary extends Component<
          { readonly children: ReactNode },
          { readonly failed: boolean }
        > {
          override state = { failed: false };

          static getDerivedStateFromError() {
            return { failed: true };
          }

          override render() {
            return this.state.failed ? null : this.props.children;
          }
        }

        export class Avatars extends Context.Service<
          Avatars,
          { readonly fetch: (image: string) => string }
        >()('og/Avatars') {
          static readonly layer = (options: Options = {}) =>
            Layer.effect(Avatars, make(options));
        }

        export class Shaped extends Base<
          Shaped,
          {
            readonly fetch: (image: string) => string;
          }
        >()('og/Shaped') {
          static make(n: number) { return n }
          catch<T = never>(onrejected?: (reason: unknown) => T) { return this }
        }

        export const after = 1
    """).lstrip("\n")
    by = {(f"{s.parent}." if s.parent else "") + s.name: s for s in scan_js.scan(src, "tsx").symbols}
    assert by["DemoBoundary"].end == by["DemoBoundary.render"].end + 1
    assert {"DemoBoundary.getDerivedStateFromError", "DemoBoundary.render", "Avatars.layer", "after",
            "Shaped.make", "Shaped.catch"} <= set(by)
    assert "Shaped.fetch" not in by            # a property of a type argument, not a member


def test_regex_literals_do_not_open_strings():
    src = textwrap.dedent("""
        const codeSpan = /`([^`]+)`/g;
        const quote = /["']/;
        export const textParts = (text: string) => text.split(codeSpan)
        export function clean(lines: string[]) {
          return lines.filter((l) => !/^\\s*`{3}/.test(l)).map(l => /'/.test(l) ? l : l.replace(/"/g, ''))
        }
        export const half = (a: number, b: number) => a / b / 2
        export const Tag = () => <div className="x">{count / 2}</div>
        export const last = 1
    """)
    code = scan_js.strip_code(src)
    assert len(code) == len(src) and code.count("\n") == src.count("\n")
    assert "`" not in code and "'" not in code and '"' not in code
    assert "a / b / 2" in code and "count / 2" in code and "</div>" in code
    names = {s.name for s in scan_js.scan(src, "tsx").symbols}
    assert {"codeSpan", "quote", "textParts", "clean", "half", "Tag", "last"} <= names


def test_members_with_a_decorator_on_the_same_line():
    """Angular writes most inputs as `@Input() title = ""`: the member starts after the decorator."""
    src = (
        "export class CardComponent {\n"
        "  @Input() title = \"\";\n"
        "  @Input({ required: true }) id!: number;\n"
        "  @Input()\n"
        "  subtitle: string | undefined;\n"
        "  @Output() closed = new EventEmitter<void>();\n"
        "  @Input() set value(v: string) { this._v = v; }\n"
        "  @Input({\n"
        "    alias: \"x\",\n"
        "  })\n"
        "  aliased = 1;\n"
        "  @Input() @HostBinding(\"attr.x\") both = 2;\n"
        "  @HostListener(\"window:resize\", [\"$event\"]) onResize(e: Event) {\n"
        "    return e;\n"
        "  }\n"
        "  @Input() handler = (a: number) => a + 1;\n"
        "  private _v = \"\";\n"
        "}\n")
    got = {(s.name, s.kind, s.line, s.end) for s in scan_js.scan(src, "card.component.ts").symbols if s.parent}
    assert got == {("title", "prop", 2, 2), ("id", "prop", 3, 3), ("subtitle", "prop", 5, 5), ("closed", "prop", 6, 6),
                   ("value", "method", 7, 7), ("aliased", "prop", 11, 11), ("both", "prop", 12, 12),
                   ("onResize", "method", 13, 15), ("handler", "method", 16, 16), ("_v", "prop", 17, 17)}
    sig = {s.name: s.sig for s in scan_js.scan(src, "card.component.ts").symbols}
    assert sig["title"] == '@Input() title = "";'            # the decorator stays in what `show` prints
