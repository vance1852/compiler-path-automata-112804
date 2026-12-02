"""地图/版本差异与同名路口身份安全测试。"""

import json
import unittest
from pathlib import Path

from pathlang.compiler import compile_document, compile_package
from pathlang.diff import (
    diff_maps,
    diff_packages,
    diff_revisions,
    diff_scope,
    naive_display_reachable,
)
from pathlang.language import parse_document
from pathlang.model import build_map, load_package

from tests._builders import (
    NAMESAKE_NAMES,
    NAMESAKE_SOURCE,
    namesake_scenario_v1,
    namesake_scenario_v2,
)

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples"


class SeedDiffTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pkg = load_package(EXAMPLES)

    def test_rev1_to_rev2_removes_exact_x_routes(self):
        report = diff_revisions(self.pkg, 1, 2)
        d = report.to_dict()
        self.assertEqual(d["map"]["removed_edges"], [["X", "OUT", "Exit"]])
        scope = next(s for s in d["scopes"] if s["statement"] == "pass")
        removed_keys = {tuple(tuple(e) for e in r["edges"]) for r in scope["routes_removed"]}
        self.assertEqual(len(scope["routes_removed"]), 2)
        self.assertIn((("G", "J", "Street"), ("J", "C", "Check"),
                       ("C", "X", "Walk"), ("X", "OUT", "Exit")), removed_keys)
        self.assertIn((("G", "K", "Boardwalk"), ("K", "C", "Check"),
                       ("C", "X", "Walk"), ("X", "OUT", "Exit")), removed_keys)
        # 差异证明里必须出现 C/Y 同名身份告警
        self.assertTrue(any("['C', 'Y']" in n for n in scope["namesake_notes"]))

    def test_rev2_to_rev3_adds_edges_but_pass_scope_unchanged(self):
        report = diff_revisions(self.pkg, 2, 3)
        d = report.to_dict()
        added = {tuple(e) for e in d["map"]["added_edges"]}
        self.assertEqual(added, {("K", "F", "Ferry"), ("F", "C", "Walk")})
        scope = next(s for s in d["scopes"] if s["statement"] == "pass")
        self.assertEqual(scope["routes_added"], [])
        self.assertEqual(scope["routes_removed"], [])
        # 新边到达的是真实节点 C（与 Y 同名），告警必须点名 C 与 Y 两个身份
        notes = " ".join(scope["namesake_notes"])
        self.assertIn("'C'", notes)
        self.assertIn("'Y'", notes)

    def test_diff_report_is_json_serializable_and_identity_keyed(self):
        report = diff_revisions(self.pkg, 1, 3)
        text = json.dumps(report.to_dict(), ensure_ascii=False)
        self.assertIn("X", text)
        # 身份键是三元组，而不是中文显示名作为键
        self.assertIn('["X", "OUT", "Exit"]', text)


class NamesakeTrapTests(unittest.TestCase):
    """两个独立入口 + 两个同名「东门检票」路口；新路把入口接起来。"""

    def compile_v(self, scenario):
        doc = parse_document(NAMESAKE_SOURCE)
        map_ = build_map(scenario, rev=2 if scenario.get("changes") else None)
        return compile_document(doc, map_, NAMESAKE_NAMES)

    def test_new_connector_unlocks_route_to_other_same_name_junction(self):
        prog1 = self.compile_v(namesake_scenario_v1())
        prog2 = self.compile_v(namesake_scenario_v2())
        md = diff_maps(prog1.map, prog2.map)
        self.assertEqual([e.key for e in md.added_edges], [("IN1", "IN2", "Street")])

        scope = diff_scope(prog1, prog2, "pass", md)
        assert scope is not None
        self.assertEqual(len(scope.routes_added), 1)
        added = scope.routes_added[0]
        # 新路线经由连接路 + 第二个入口的 Road 段，抵达的是 G2（不是 G1）
        self.assertEqual(added.nodes,
                         ["IN1", "IN2", "J2", "G2", "Y2", "OUT"])
        self.assertEqual(added.edges[-3].v, "G2")
        self.assertNotIn("G1", added.nodes)

        notes = " ".join(scope.namesake_notes)
        self.assertIn("G1", notes)
        self.assertIn("G2", notes)
        self.assertIn("东门检票", notes)
        self.assertTrue(scope.identity_safe)

    def test_naive_display_name_diff_is_ambiguous(self):
        prog1 = self.compile_v(namesake_scenario_v1())
        prog2 = self.compile_v(namesake_scenario_v2())
        naive1 = naive_display_reachable(prog1, "pass")
        naive2 = naive_display_reachable(prog2, "pass")
        # 朴素显示名视图里，「东门检票」把 G1/G2 两个身份压成同一个标签；
        # 两个版本都能看到该显示名，无法据此给出“新路线抵达哪个路口”的证明。
        self.assertIn("东门检票", naive1)
        self.assertIn("东门检票", naive2)

        def display_key(route_nodes, aliases):
            return tuple(aliases.get(n, n) for n in route_nodes)

        aliases = namesake_scenario_v2()["aliases"]
        all_routes = prog2.statements["pass"].routes
        g2_route = next(r for r in all_routes if "G2" in r.nodes)
        key_g2 = display_key(g2_route.nodes, aliases)
        old_g1 = prog1.statements["pass"].routes[0]
        key_g1 = display_key(old_g1.nodes, aliases)
        # 检票位置的显示名相同 —— 这正是同名标识不能作为差异证明的原因
        self.assertEqual(key_g2[g2_route.nodes.index("G2")], "东门检票")
        self.assertEqual(key_g1[old_g1.nodes.index("G1")], "东门检票")
        # 而真实边三元组身份不同
        self.assertNotEqual(g2_route.key, old_g1.key)
        self.assertTrue(any(e.cls == "Check" and e.v == "G2" for e in g2_route.edges))
        self.assertTrue(any(e.cls == "Check" and e.v == "G1" for e in old_g1.edges))

    def test_package_to_package_diff(self):
        import tempfile
        import shutil

        with tempfile.TemporaryDirectory() as tmp:
            a = Path(tmp) / "mapA"
            b = Path(tmp) / "mapB"
            a.mkdir(); b.mkdir()
            (a / "source.txt").write_text(NAMESAKE_SOURCE, encoding="utf-8")
            (b / "source.txt").write_text(NAMESAKE_SOURCE, encoding="utf-8")
            (a / "scenario.json").write_text(
                json.dumps(namesake_scenario_v1(), ensure_ascii=False), encoding="utf-8")
            (b / "scenario.json").write_text(
                json.dumps(namesake_scenario_v2(), ensure_ascii=False), encoding="utf-8")
            (a / "names.json").write_text(json.dumps(NAMESAKE_NAMES, ensure_ascii=False),
                                           encoding="utf-8")
            (b / "names.json").write_text(json.dumps(NAMESAKE_NAMES, ensure_ascii=False),
                                           encoding="utf-8")
            report = diff_packages(a, b)
            d = report.to_dict()
            self.assertEqual(d["map"]["added_edges"], [["IN1", "IN2", "Street"]])
            self.assertTrue(any(s["statement"] == "pass" and s["routes_added"]
                                for s in d["scopes"]))


if __name__ == "__main__":
    unittest.main()
