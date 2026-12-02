"""在途行程在线续接、重新取导览与现场交接分级测试。"""

import unittest
from pathlib import Path

from pathlang.compiler import compile_document, compile_package
from pathlang.model import build_map, load_package
from pathlang.online import triage_package, triage_program

from tests._builders import (
    NAMESAKE_NAMES,
    NAMESAKE_SOURCE,
    SEED_NAMES,
    SEED_SOURCE,
    in_memory_package,
    seed_scenario,
)

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples"


class SeedTriageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pkg = load_package(EXAMPLES)
        cls.report = triage_package(cls.pkg, rev=3)
        cls.by_id = {t.visit_id: t for t in cls.report.trips}

    def test_summary_classification(self):
        self.assertEqual(self.report.to_dict()["summary"],
                         {"continuable": ["I2"], "needs_handover": ["I1"]})

    def test_i1_stranded_with_exact_declarations_and_roads(self):
        i1 = self.by_id["I1"]
        self.assertEqual(i1.status, "needs_handover")
        self.assertEqual(i1.current_node, "X")
        self.assertEqual(i1.continuations, [])
        kinds = {b.kind for b in i1.blockers}
        self.assertIn("closed_edge", kinds)
        self.assertIn("no_reverse", kinds)
        closed = [b for b in i1.blockers if b.kind == "closed_edge"][0]
        self.assertEqual(closed.edges, [["X", "OUT", "Exit"]])
        self.assertIn("changes[rev=2]", closed.citation)
        no_rev = [b for b in i1.blockers if b.kind == "no_reverse"][0]
        self.assertEqual(no_rev.node, "X")
        self.assertIn("can_reverse=false", no_rev.citation)
        # 回执与实际边回放一致：I1 确实在 J->C 的 Check 边上用过资格
        self.assertTrue(i1.receipt_consistent)
        # 平行边歧义被显式记录：stairs 具体化不存活，Street 具体化存活
        classes = [p["edge_classes"] for p in i1.prefix_resolutions]
        self.assertIn(["Street", "Check", "Walk"], classes)
        self.assertIn(["stairs", "Check", "Walk"], classes)
        self.assertTrue(any(p["replay_survives"] for p in i1.prefix_resolutions))
        self.assertTrue(any(not p["replay_survives"] for p in i1.prefix_resolutions))

    def test_i1_old_plan_remainder_closed_not_used_as_proof(self):
        i1 = self.by_id["I1"]
        self.assertTrue(i1.old_plan)
        for plan in i1.old_plan:
            if plan.closed_remainder_edges:
                self.assertEqual(plan.closed_remainder_edges, [["X", "OUT", "Exit"]])
                self.assertFalse(plan.remainder_open_now)
        # 结论仍来自当前地图搜索：零余段
        self.assertEqual(i1.continuations, [])
        self.assertIn("不能据旧导览证明可达", i1.summary)

    def test_i2_continuable_via_other_still_open_branch(self):
        i2 = self.by_id["I2"]
        self.assertEqual(i2.status, "continuable")
        self.assertEqual(len(i2.continuations), 1)
        cont = i2.continuations[0]
        self.assertEqual(cont.nodes, ["C", "Y", "OUT"])
        self.assertEqual(cont.edges, [["C", "Y", "Walk"], ["Y", "OUT", "Exit"]])
        # 验票资格沿实际前缀携带（已使用），余段不再出现 Check 消费
        self.assertEqual(cont.check_used, ["RequireCheck"])
        self.assertEqual([t["atom"] for t in cont.trace], ["Walk", "Exit"])
        self.assertTrue(i2.receipt_consistent)
        # 旧计划中经 Y 的余段仍开放
        open_plans = [o for o in i2.old_plan if o.remainder_open_now]
        self.assertTrue(any(o.remainder_edges == [["C", "Y", "Walk"],
                                                  ["Y", "OUT", "Exit"]]
                            for o in open_plans))

    def test_triage_runs_at_each_revision(self):
        r1 = triage_package(self.pkg, rev=1)
        by1 = {t.visit_id: t for t in r1.trips}
        # rev1 时 X->OUT 未闭：I1 从 X 仍可走到 OUT
        self.assertEqual(by1["I1"].status, "continuable")
        self.assertEqual(by1["I1"].continuations[0].nodes, ["X", "OUT"])


class RefetchQualificationTests(unittest.TestCase):
    """同一票重新取导览不得获得新验票资格；余段只认实际前缀。"""

    def _package_with_ferry_trip(self, check_spent):
        scenario = seed_scenario()
        # 去掉既有 visits/closures/modes，换一条“乘新轮渡抵达 C”的行程
        scenario["visits"] = [
            {"id": "R1", "walked": ["G", "K", "F", "C"], "check_spent": check_spent},
        ]
        scenario["modes"] = {"R1": "can_divert"}
        scenario["closures"] = []
        return in_memory_package(scenario)

    def test_ferry_only_prefix_does_not_grant_check_qualification(self):
        pkg = self._package_with_ferry_trip(check_spent=False)
        report = triage_package(pkg, rev=3)
        verdict = report.trips[0]
        # 前缀 G-K-F-C 在 pass 下于 Check 槽位失败（Ferry 不是 Check），
        # 工具不会因为“重新编译/重新取导览”而把轮渡到达当成验票。
        self.assertEqual(verdict.status, "needs_handover")
        self.assertEqual(verdict.continuations, [])
        kinds = {b.kind for b in verdict.blockers}
        self.assertTrue(kinds & {"prefix_mismatch", "pattern_gap"})

    def test_replayed_check_state_blocks_second_check_in_suffix(self):
        # 构造一张图：行程已在第一个 Check 边验票并到达 A，
        # 前方还有一条 Check 边 A->C（试图第二次验票），再到 Exit。
        scenario = {
            "edges": [["G", "A", "Check"], ["A", "C", "Check"],
                      ["C", "OUT", "Exit"]],
            "aliases": {}, "changes": [],
            "visits": [{"id": "Q1", "walked": ["G", "A"], "check_spent": True}],
            "modes": {"Q1": "can_divert"}, "closures": [],
        }
        source = ("path pass = Gate -> Check -> Check -> Exit\n"
                  "once RequireCheck at Check\n")
        pkg = in_memory_package(scenario, source=source,
                               names={"sites": {"Gate": {"node": "G"}}})
        report = triage_package(pkg, rev=None)
        verdict = report.trips[0]
        # 前缀 G->A 已消费 RequireCheck；余段 A->C 是第二条 Check，
        # once 语义下不能再用，因此找不到合法余段 -> 交接，并给出 once 阻断。
        self.assertEqual(verdict.status, "needs_handover")
        self.assertTrue(any(b.kind == "once" for b in verdict.blockers),
                        [b.to_dict() for b in verdict.blockers])

    def test_triage_does_not_mutate_compiled_program(self):
        pkg = in_memory_package(seed_scenario())
        prog1 = compile_package(pkg, rev=3)
        snap = prog1.artifact()["map_fingerprint"]
        triage_package(pkg, rev=3)
        prog2 = compile_package(pkg, rev=3)
        self.assertEqual(prog2.artifact()["map_fingerprint"], snap)


class RegistrationOverlayTests(unittest.TestCase):
    """现场登记新路线后，重新编译并重新分级既有行程（不改动交接字节）。"""

    def test_new_rescue_edge_regrades_i1_to_continuable(self):
        pkg = load_package(EXAMPLES)
        before = triage_package(pkg, rev=3)
        self.assertEqual({t.visit_id: t.status for t in before.trips},
                         {"I1": "needs_handover", "I2": "continuable"})
        overlay = {"rev": 4, "added": [["X", "Y", "Walk"]],
                   "note": "现场登记 X->Y 新接驳，为被困 X 的 I1 提供绕行"}
        after = triage_package(pkg, overlay=overlay)
        by_id = {t.visit_id: t for t in after.trips}
        self.assertEqual(by_id["I1"].status, "continuable", by_id["I1"].summary)
        self.assertEqual(by_id["I1"].continuations[0].nodes, ["X", "Y", "OUT"])
        self.assertEqual(by_id["I1"].continuations[0].edges,
                         [["X", "Y", "Walk"], ["Y", "OUT", "Exit"]])
        # I2 不受影响，仍走 C->Y->OUT
        self.assertEqual(by_id["I2"].status, "continuable")
        # 原始交接包字节与修订链未被 overlay 修改
        self.assertEqual(pkg.scenario["changes"][-1]["rev"], 3)

    def test_overlay_closure_can_block_existing_branch(self):
        pkg = load_package(EXAMPLES)
        overlay = {"rev": 4, "closed": ["C", "Y"]}  # 关闭 I2 的续接段起点
        after = triage_package(pkg, overlay=overlay)
        by_id = {t.visit_id: t for t in after.trips}
        self.assertEqual(by_id["I2"].status, "needs_handover")
        kinds = {b.kind for b in by_id["I2"].blockers}
        self.assertIn("closed_edge", kinds)
        closed = [b for b in by_id["I2"].blockers if b.kind == "closed_edge"]
        self.assertTrue(any(e[0] == "C" and e[1] == "Y" for b in closed for e in b.edges))


class TwoEntranceContinuationTests(unittest.TestCase):
    """同名陷阱地图上，连接新路后既有行程按真实位置续接。"""

    def test_trip_on_g2_branch_continues_after_connector_added(self):
        from tests._builders import namesake_scenario_v2
        scenario = namesake_scenario_v2()
        scenario["visits"] = [
            # 游客从入口 IN1 经 rev2 新接的入口连接路走到同名路口 G2
            # （显示名「东门检票」，真实身份不同于 G1），已完成验票。
            {"id": "E1", "walked": ["IN1", "IN2", "J2", "G2"], "check_spent": True},
        ]
        scenario["modes"] = {"E1": "can_divert"}
        scenario["closures"] = []
        pkg = in_memory_package(scenario, source=NAMESAKE_SOURCE, names=NAMESAKE_NAMES)
        report = triage_package(pkg, rev=2)
        v = report.trips[0]
        self.assertEqual(v.status, "continuable", v.summary)
        self.assertEqual(v.continuations[0].nodes, ["G2", "Y2", "OUT"])


if __name__ == "__main__":
    unittest.main()
