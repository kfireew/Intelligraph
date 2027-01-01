import os
import sys
import textwrap

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def write_tree(root, files: dict):
    for rel, content in files.items():
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(textwrap.dedent(content).lstrip("\n"))
    return str(root)


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("INTELLIGRAPH_HOME", str(tmp_path / "_home"))
    monkeypatch.delenv("INTELLIGRAPH_REPOS", raising=False)


SHAPES_LIB = {
    "package.json": '{"name": "@acme/shapes", "main": "src/index.ts"}',
    "src/index.ts": """
        export * from './kinds'
        export { area } from './geometry'
        export type { Point } from './geometry'
    """,
    "src/kinds.ts": """
        /** Every shape the editor can draw. */
        export enum ShapeKind {
          Circle = 'circle',
          Square = 'square',
        }

        export type ShapeName = keyof typeof ShapeKind

        export const SHAPE_LABELS: Record<ShapeKind, string> = {
          [ShapeKind.Circle]: 'Circle',
          [ShapeKind.Square]: 'Square',
        }
    """,
    "src/geometry.ts": """
        import { ShapeKind } from './kinds'

        export interface Point {
          x: number
          y: number
        }

        // Area of a unit shape.
        export function area(kind: ShapeKind, size: number): number {
          switch (kind) {
            case ShapeKind.Circle:
              return Math.PI * size * size
            case ShapeKind.Square:
              return size * size
          }
        }

        function unused(p: Point) {
          return p.x
        }
    """,
    "tests/geometry.test.ts": """
        import { area } from '../src/geometry'
        import { ShapeKind } from '../src/kinds'

        test('area', () => {
          expect(area(ShapeKind.Square, 2)).toBe(4)
        })
    """,
}

EDITOR_APP = {
    "package.json": '{"name": "editor-app", "dependencies": {"@acme/shapes": "*", "@acme/ui-kit": "*"}}',
    "tsconfig.json": '{"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["src/*"]}}}',
    "src/main.ts": """
        import { ShapeKind, area } from '@acme/shapes'
        import { Toolbar } from '@/toolbar'
        import { Button, type ButtonProps } from '@acme/ui-kit'

        export function start() {
          const bar = new Toolbar()
          bar.add(ShapeKind.Circle)
          return area(ShapeKind.Circle, 3)
        }

        export const props: ButtonProps = { label: 'go' }
        export const button = Button(props)
    """,
    "src/toolbar.ts": """
        import type { ShapeKind } from '@acme/shapes'

        const ICONS: Record<ShapeKind, string> = { circle: 'o', square: '#' }

        export class Toolbar {
          private items: ShapeKind[] = []

          add(kind: ShapeKind) {
            this.items.push(kind)
            this.render()
          }

          render = () => {
            return this.items.map((k) => ICONS[k]).join(' ')
          }
        }
    """,
    "node_modules/@acme/ui-kit/package.json": '{"name": "@acme/ui-kit", "types": "dist/index.d.ts"}',
    "node_modules/@acme/ui-kit/dist/index.d.ts": """
        export * from './button';
    """,
    "node_modules/@acme/ui-kit/dist/button.d.ts": """
        export interface ButtonProps {
            label: string;
            disabled?: boolean;
        }
        export declare function Button(props: ButtonProps): string;
    """,
}

PY_APP = {
    "shop/__init__.py": """
        from .cart import Cart as Cart
        from .pricing import total_price
    """,
    "shop/cart.py": """
        from .pricing import total_price, TAX_RATE


        class Cart:
            \"\"\"Items a customer intends to buy.\"\"\"

            def __init__(self):
                self.items = []

            def add(self, name, price):
                self.items.append((name, price))

            def total(self):
                return total_price(p for _, p in self.items)

            def checkout(self):
                amount = self.total()
                return amount * (1 + TAX_RATE)
    """,
    "shop/pricing.py": """
        TAX_RATE = 0.2


        def total_price(prices):
            \"\"\"Sum of all prices.\"\"\"
            return sum(prices)
    """,
    "tests/test_cart.py": """
        import shop
        from shop.cart import Cart


        def test_total():
            c = Cart()
            c.add("tea", 3)
            assert c.total() == 3
            assert shop.total_price([1, 2]) == 3
    """,
    "README.md": """
        # Shop

        A tiny shop.

        ## Checkout flow

        The cart computes totals and applies tax at checkout.
    """,
}


@pytest.fixture
def shapes_repo(tmp_path):
    return write_tree(tmp_path / "shapes", SHAPES_LIB)


@pytest.fixture
def editor_repo(tmp_path):
    return write_tree(tmp_path / "editor", EDITOR_APP)


@pytest.fixture
def py_repo(tmp_path):
    return write_tree(tmp_path / "shop-app", PY_APP)
