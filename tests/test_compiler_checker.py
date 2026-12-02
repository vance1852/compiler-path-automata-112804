"""编译器与路线核对的语义测试（含合成地图上的全部语言特性）。"""

import unittest
from pathlib import Path

from pathlang.compiler import compile_document, compile_package
from pathlang.engine import Route, resolve_node_route
from pathlang.language import parse_document
from pathlang.model import Edge, build_map, load_package

from tests._builders import SEED_NAMES, SEED_SOURCE, seed_scenario

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples"


def compile_source_against(scenario: dict, source: str, names: dict | None = None,
                           rev: int | None = None):
    doc = parse_document(source)
    map_ = build_map(scenario, rev=rev)
    return compile_document(doc, map_, names or {"sites": {"Gate": {"node": "G"}}})


class SeedScenarioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pkg = load_package(EXAMPLES)

    def test_manifest_and_sidecar_loaded(self):
        self.assertTrue(self.pkg.manifest_verified)
        self.assertEqual(self.pkg.names["sites"]["Gate"]["node"], "G")

    def test_rev1_has_four_pass_routes(self):
        prog = compile_package(self.pkg, rev=1)
        routes = prog.statements["pass"].routes
        keys = {r.key for r in routes}
        self.assertEqual(len(routes), 4)
        self.assertIn(
            (("G", "J", "Street"), ("J", "C", "Check"), ("C", "X", "Walk"), ("X", "OUT", "Exit")),
            keys)
        self.assertIn(
            (("G", "K", "Boardwalk"), ("K", "C", "Check"), ("C", "Y", "Walk"), ("Y", "OUT", "Exit")),
            keys)

    def test_rev2_and_rev3_pass_scope_is_two_y_routes(self):
        for rev in (2, 3):
            prog = compile_package(self.pkg, rev=rev)
            nodesets = {tuple(r.nodes) for r in prog.statements["pass"].routes}
            self.assertEqual(nodesets, {
                ("G", "J", "C", "Y", "OUT"),
                ("G", "K", "C", "Y", "OUT"),
            }, f"rev={rev}")

    def test_canonical_routes_allowed_at_appropriate_revs(self):
        p1 = compile_package(self.pkg, rev=1)
        p3 = compile_package(self.pkg, rev=3)
        ok_x = p1.check_nodes(["G", "J", "C", "X", "OUT"], "pass",
                              ["Street", "Check", "Walk", "Exit"])
        self.assertTrue(ok_x[0].allowed)
        ok_y = p3.check_nodes(["G", "K", "C", "Y", "OUT"], "pass",
                              ["Boardwalk", "Check", "Walk", "Exit"])
        self.assertTrue(ok_y[0].allowed)
        # 同一条 X 路线在 rev3 被版本闭路精确否决
        closed = p3.check_nodes(["G", "J", "C", "X", "OUT"], "pass",
                                ["Street", "Check", "Walk", "Exit"])
        self.assertFalse(closed[0].allowed)
        self.assertEqual(closed[0].reason, "closed_edge")
        self.assertIn("X -> OUT [Exit]", closed[0].explanation)
        self.assertIn("changes[rev=2]", closed[0].explanation)

    def test_stairs_parallel_edge_excluded_with_citation(self):
        prog = compile_package(self.pkg, rev=3)
        outcome = prog.check_nodes(
            ["G", "J", "C", "Y", "OUT"], "pass",
            ["stairs", "Check", "Walk", "Exit"])[0]
        self.assertFalse(outcome.allowed)
        self.assertEqual(outcome.reason, "excluded")
        self.assertIn("exclude stairs in accessible", outcome.explanation)
        self.assertIn("G -> J [stairs]", outcome.explanation)
        # 编译产物把排除规则解析到具体边
        rule = prog.artifact()["exclude_rules"][0]
        self.assertEqual(rule["concrete_excluded_edges"], [["G", "J", "stairs"]])

    def test_node_only_route_resolves_parallel_edges_and_reports_both(self):
        prog = compile_package(self.pkg, rev=3)
        outcomes = prog.check_nodes(["G", "J", "C", "Y", "OUT"], "pass")
        classes = {tuple(o.route.edge_classes()) for o in outcomes}
        self.assertIn(("Street", "Check", "Walk", "Exit"), classes)
        self.assertIn(("stairs", "Check", "Walk", "Exit"), classes)
        allowed = [o for o in outcomes if o.allowed]
        denied = [o for o in outcomes if not o.allowed]
        self.assertEqual(len(allowed), 1)
        self.assertEqual(allowed[0].route.edges[0].cls, "Street")
        self.assertEqual(denied[0].reason, "excluded")

    def test_ferry_bypass_does_not_satisfy_pass(self):
        prog = compile_package(self.pkg, rev=3)
        outcome = prog.check_nodes(
            ["G", "K", "F", "C", "Y", "OUT"], "pass",
            ["Boardwalk", "Ferry", "Walk", "Walk", "Exit"])[0]
        self.assertFalse(outcome.allowed)
        self.assertEqual(outcome.reason, "pattern_mismatch")
        self.assertIn("Ferry", outcome.explanation)

    def test_check_effect_traced_and_marked_used_once(self):
        prog = compile_package(self.pkg, rev=1)
        outcome = prog.check_nodes(
            ["G", "K", "C", "Y", "OUT"], "pass",
            ["Boardwalk", "Check", "Walk", "Exit"])[0]
        self.assertTrue(outcome.allowed)
        self.assertEqual(outcome.check_used, ["RequireCheck"])
        atoms = [t.atom for t in outcome.trace]
        self.assertEqual(atoms, ["Gate", "Boardwalk", "Check", "Walk", "Exit"])

    def test_forward_reference_to_future_road_class_compiles_at_rev1(self):
        prog1 = compile_package(self.pkg, rev=1)
        # Ferry 在 rev1 地图不存在，但源码引用合法：编译成功且有告警标签
        self.assertIn("Ferry", prog1.resolver.unmapped_labels)
        self.assertEqual(prog1.statements["east"].routes, [])
        prog3 = compile_package(self.pkg, rev=3)
        self.assertNotIn("Ferry", prog3.resolver.unmapped_labels)
        # 完整 east 仍不可实现（Street 末端 J 与 Ferry 起点 K 不相接）
        self.assertEqual(prog3.statements["east"].routes, [])


class LanguageFeatureTests(unittest.TestCase):
    def test_star_matches_empty_segment(self):
        scenario = {
            "edges": [["G", "C", "Check"], ["C", "OUT", "Exit"],
                      ["C", "W1", "Walk"], ["W1", "OUT", "Exit"],
                      ["W1", "W2", "Walk"], ["W2", "OUT", "Exit"]],
            "aliases": {}, "changes": [], "visits": [],
        }
        source = "path p = Gate -> Check -> Walk* -> Exit\n"
        prog = compile_source_against(scenario, source)
        # Walk* 取 0 段：Check 后直接 Exit
        zero = prog.check_nodes(["G", "C", "OUT"], "p", ["Check", "Exit"])[0]
        self.assertTrue(zero.allowed, zero.explanation)
        # 1 段 Walk
        one = prog.check_nodes(["G", "C", "W1", "OUT"], "p",
                               ["Check", "Walk", "Exit"])[0]
        self.assertTrue(one.allowed, one.explanation)
        # 2 段 Walk（重复）
        two = prog.check_nodes(["G", "C", "W1", "W2", "OUT"], "p",
                               ["Check", "Walk", "Walk", "Exit"])[0]
        self.assertTrue(two.allowed, two.explanation)

    def test_plus_requires_at_least_one(self):
        scenario = {"edges": [["G", "A", "Road"], ["A", "OUT", "Exit"],
                              ["G", "OUT", "Exit"]],
                    "aliases": {}, "changes": [], "visits": []}
        source = "path p = Gate -> Road+ -> Exit\n"
        prog = compile_source_against(scenario, source)
        missing = prog.check_nodes(["G", "OUT"], "p", ["Exit"])[0]
        self.assertFalse(missing.allowed)
        ok = prog.check_nodes(["G", "A", "OUT"], "p", ["Road", "Exit"])[0]
        self.assertTrue(ok.allowed, ok.explanation)

    def test_bounded_repetition_range(self):
        scenario = {"edges": [["G", "A", "R"], ["A", "B", "R"], ["B", "C", "R"],
                              ["B", "OUT", "Exit"], ["C", "OUT", "Exit"]],
                     "aliases": {}, "changes": [], "visits": []}
        source = "path p = Gate -> R{2} -> Exit\n"
        prog = compile_source_against(scenario, source)
        two = prog.check_nodes(["G", "A", "B", "OUT"], "p", ["R", "R", "Exit"])[0]
        self.assertTrue(two.allowed, two.explanation)
        three = prog.check_nodes(["G", "A", "B", "C", "OUT"], "p",
                                 ["R", "R", "R", "Exit"])[0]
        self.assertFalse(three.allowed)

    def test_mutual_and_forward_name_references(self):
        scenario = {"edges": [["G", "J", "Street"], ["J", "K", "Boardwalk"],
                              ["K", "OUT", "Exit"]],
                    "aliases": {}, "changes": [], "visits": []}
        # pass 在前、east 居中、mid 在后：全部前向引用；east 引用 mid。
        source = (
            "path pass = Gate -> east -> Exit\n"
            "zone east = Street -> mid\n"
            "zone mid = Boardwalk\n"
        )
        prog = compile_source_against(scenario, source)
        out = prog.check_nodes(["G", "J", "K", "OUT"], "pass",
                               ["Street", "Boardwalk", "Exit"])[0]
        self.assertTrue(out.allowed, out.explanation)
        self.assertEqual([t.atom for t in out.trace],
                         ["Gate", "Street", "Boardwalk", "Exit"])

    def test_recursive_name_has_explainable_repetition_semantics(self):
        scenario = {"edges": [["G", "W1", "Walk"], ["W1", "W2", "Walk"],
                              ["W2", "OUT", "Exit"], ["W1", "OUT", "Exit"],
                              ["G", "OUT", "Exit"]],
                    "aliases": {}, "changes": [], "visits": []}
        # loop 递归引用自身（被 ? 包裹），语义为一段或多段 Walk。
        source = (
            "zone loop = Walk -> loop?\n"
            "path p = Gate -> loop -> Exit\n"
        )
        prog = compile_source_against(scenario, source)
        two_walks = prog.check_nodes(["G", "W1", "W2", "OUT"], "p",
                                     ["Walk", "Walk", "Exit"])[0]
        self.assertTrue(two_walks.allowed, two_walks.explanation)
        one_walk = prog.check_nodes(["G", "W1", "OUT"], "p", ["Walk", "Exit"])[0]
        self.assertTrue(one_walk.allowed, one_walk.explanation)
        no_walk = prog.check_nodes(["G", "OUT"], "p", ["Exit"])[0]
        self.assertFalse(no_walk.allowed)

    def test_once_blocks_second_validation(self):
        scenario = {"edges": [["G", "A", "Check"], ["A", "C", "Check"],
                              ["C", "OUT", "Exit"]],
                    "aliases": {}, "changes": [], "visits": []}
        source = ("path p = Gate -> Check -> Check -> Exit\n"
                  "once RequireCheck at Check\n")
        prog = compile_source_against(scenario, source)
        twice = prog.check_nodes(["G", "A", "C", "OUT"], "p",
                                 ["Check", "Check", "Exit"])[0]
        self.assertFalse(twice.allowed)
        self.assertEqual(twice.reason, "once_violation")
        self.assertIn("RequireCheck", twice.explanation)
        # 只有一条 Check 边且模式只要求一个 Check 原子时正常通过。
        scenario_one = {"edges": [["G", "A", "Check"], ["A", "OUT", "Exit"]],
                        "aliases": {}, "changes": [], "visits": []}
        source2 = ("path q = Gate -> Check -> Exit\n"
                   "once RequireCheck at Check\n")
        prog2 = compile_source_against(scenario_one, source2)
        ok = prog2.check_nodes(["G", "A", "OUT"], "q", ["Check", "Exit"])[0]
        self.assertTrue(ok.allowed, ok.explanation)
        self.assertEqual(ok.check_used, ["RequireCheck"])

    def test_exclude_scoped_to_named_zone(self):
        scenario = {"edges": [["G", "J", "Street"], ["J", "OUT", "Exit"]],
                    "aliases": {}, "changes": [], "visits": []}
        source = (
            "zone corridor = Street\n"
            "exclude Street in corridor\n"
            "path p = Gate -> Street -> Exit\n"
        )
        prog = compile_source_against(scenario, source)
        outcome = prog.check_nodes(["G", "J", "OUT"], "p", ["Street", "Exit"])[0]
        self.assertFalse(outcome.allowed)
        self.assertEqual(outcome.reason, "excluded")
        rule = prog.exclude_rules[0]
        self.assertEqual(rule.scope.kind, "def")
        self.assertEqual(prog.realized["corridor"], {("G", "J", "Street")})
        self.assertIn("corridor", outcome.explanation)

    def test_new_road_makes_combination_satisfiable(self):
        base = {"edges": [["G", "K", "Boardwalk"]], "aliases": {},
                "changes": [], "visits": []}
        upgraded = {"edges": [["G", "K", "Boardwalk"]], "aliases": {},
                    "changes": [{"rev": 2, "added": [["K", "F", "Ferry"],
                                                     ["F", "C", "Walk"]]}],
                    "visits": []}
        source = "zone east = Boardwalk -> Ferry -> Walk\n"
        p1 = compile_source_against(base, source)
        map_v2 = build_map(upgraded, rev=2)
        p2 = compile_document(parse_document(source), map_v2, {"sites": {}})
        self.assertEqual(p1.statements["east"].routes, [])
        routes = p2.statements["east"].routes
        self.assertEqual(len(routes), 1)
        self.assertEqual(tuple(routes[0].nodes), ("G", "K", "F", "C"))
        self.assertEqual(routes[0].key,
                         (("G", "K", "Boardwalk"), ("K", "F", "Ferry"), ("F", "C", "Walk")))

    def test_route_object_validates_alignment(self):
        with self.assertRaises(ValueError):
            Route(nodes=["G", "C"], edges=[Edge("G", "X", "Walk")])


if __name__ == "__main__":
    unittest.main()
