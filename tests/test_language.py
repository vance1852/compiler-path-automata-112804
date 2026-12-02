"""路径语言解析与错误定位测试。"""

import unittest

from pathlang.language import (
    Alt,
    Atom,
    Concat,
    ExcludeStmt,
    LanguageError,
    OnceStmt,
    PathDef,
    Repeat,
    ZoneDef,
    parse_document,
)


class ParserTests(unittest.TestCase):
    def test_seed_source_structure(self):
        doc = parse_document(
            "path pass = Gate -> (Street | Boardwalk)+ -> Check -> Walk* -> Exit\n"
            "exclude stairs in accessible\n"
            "once RequireCheck at Check\n"
            "zone east = Street -> Ferry -> Walk\n"
        )
        self.assertEqual([type(s) for s in doc.statements],
                         [PathDef, ExcludeStmt, OnceStmt, ZoneDef])
        p = doc.paths()["pass"]
        self.assertEqual(p.name, "pass")
        self.assertIsInstance(p.expr, Concat)
        atoms = []

        def collect(e):
            if isinstance(e, Atom):
                atoms.append(e.name)
            elif isinstance(e, Concat):
                for part in e.parts:
                    collect(part)
            elif isinstance(e, Alt):
                for b in e.branches:
                    collect(b)
            elif isinstance(e, Repeat):
                collect(e.inner)

        collect(p.expr)
        self.assertEqual(atoms, ["Gate", "Street", "Boardwalk", "Check", "Walk", "Exit"])

        # 重复量词的上下界
        repeats = []

        def find_rep(e):
            if isinstance(e, Repeat):
                repeats.append(e)
                find_rep(e.inner)
            elif isinstance(e, Concat):
                for x in e.parts:
                    find_rep(x)
            elif isinstance(e, Alt):
                for x in e.branches:
                    find_rep(x)

        find_rep(p.expr)
        by_atom = {}
        for r in repeats:
            self.assertIsInstance(r.inner, (Alt, Atom))
            name = r.inner.branches[0].name if isinstance(r.inner, Alt) else r.inner.name
            by_atom[name] = (r.lo, r.hi)
        self.assertEqual(by_atom["Street"], (1, None))   # + 作用于备选组
        self.assertEqual(by_atom["Walk"], (0, None))     # * 允许空段

    def test_bounded_ranges(self):
        doc = parse_document("path p = A{2} -> B{1,3} -> C{0,}\n")
        p = doc.paths()["p"]
        reps = []

        def walk(e):
            if isinstance(e, Repeat):
                reps.append(e)
                walk(e.inner)
            elif isinstance(e, Concat):
                for x in e.parts:
                    walk(x)
        walk(p.expr)
        bounds = {(r.inner.name): (r.lo, r.hi) for r in reps}
        self.assertEqual(bounds["A"], (2, 2))
        self.assertEqual(bounds["B"], (1, 3))
        self.assertEqual(bounds["C"], (0, None))

    def test_optional_and_implicit_concat(self):
        doc = parse_document("path p = A? B -> (C|D)*\n")
        p = doc.paths()["p"]
        self.assertIsInstance(p.expr, Concat)
        names = []
        for part in p.expr.parts:
            if isinstance(part, Repeat) and isinstance(part.inner, Atom):
                names.append((part.inner.name, part.lo, part.hi))
            elif isinstance(part, Atom):
                names.append((part.name, 1, 1))
            elif isinstance(part, Repeat) and isinstance(part.inner, Alt):
                names.append(("ALT", part.lo, part.hi))
        self.assertIn(("A", 0, 1), names)
        self.assertIn(("B", 1, 1), names)
        self.assertIn(("ALT", 0, None), names)

    def test_comments_and_blank_lines(self):
        doc = parse_document("# 头部注释\n\npath p = A -> B # 行尾注释\n")
        self.assertEqual(len(doc.statements), 1)
        self.assertEqual(doc.paths()["p"].expr.parts[0].name, "A")

    def test_exclude_without_scope(self):
        doc = parse_document("exclude stairs\n")
        stmt = doc.statements[0]
        self.assertIsInstance(stmt, ExcludeStmt)
        self.assertEqual((stmt.target, stmt.scope), ("stairs", None))

    def test_error_has_line_and_source(self):
        with self.assertRaises(LanguageError) as ctx:
            parse_document("path p = A ->\n")
        err = ctx.exception
        self.assertEqual(err.line, 1)
        self.assertIn("期望", str(err))

    def test_illegal_range(self):
        with self.assertRaises(LanguageError):
            parse_document("path p = A{3,2}\n")

    def test_unknown_character(self):
        with self.assertRaises(LanguageError):
            parse_document("path p = A @ B\n")


if __name__ == "__main__":
    unittest.main()
