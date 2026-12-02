"""端到端演练报告与 CLI 冒烟测试。"""

import contextlib
import io
import json
import unittest
from pathlib import Path

from pathlang.cli import main
from pathlang.report import build_drill, render_drill_text

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples"


class DrillEndToEndTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.drill = build_drill(EXAMPLES)

    def test_all_probes_match_expectations(self):
        self.assertIsNotNone(self.drill["probes"])
        self.assertGreaterEqual(len(self.drill["probes"]), 6)
        for p in self.drill["probes"]:
            self.assertTrue(
                p["matches_expectation"],
                f"探针 {p['id']} 期望 {p['expected_allowed']} 实际 {p['allowed']}：{p['explanation']}",
            )

    def test_drill_contains_diff_chain_and_triage(self):
        self.assertEqual(self.drill["revision_chain"], [1, 2, 3])
        self.assertEqual(len(self.drill["diffs"]), 2)
        tri = self.drill["triage"]["summary"]
        self.assertEqual(tri["continuable"], ["I2"])
        self.assertEqual(tri["needs_handover"], ["I1"])
        text = render_drill_text(self.drill)
        self.assertIn("联票路径语言", text)
        self.assertIn("I1", text)
        self.assertIn("X -> OUT [Exit]", text)
        self.assertIn("滨河检票", text)
        # 报告可 JSON 序列化
        json.dumps(self.drill, ensure_ascii=False)

    def test_cli_drill_exit_zero(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = main(["drill", str(EXAMPLES)])
        self.assertEqual(rc, 0)
        self.assertIn("可续：['I2']", buf.getvalue())

    def test_cli_check_and_info(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = main(["check", str(EXAMPLES), "--nodes", "G,K,C,Y,OUT",
                       "--classes", "Boardwalk,Check,Walk,Exit", "--rev", "3"])
        self.assertEqual(rc, 0)
        self.assertIn("允许", buf.getvalue())

        buf2 = io.StringIO()
        with contextlib.redirect_stdout(buf2):
            rc = main(["info", str(EXAMPLES)])
        self.assertEqual(rc, 0)
        info = json.loads(buf2.getvalue())
        self.assertIn("I1", info["visits"])

    def test_cli_triage_json_only(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = main(["triage", str(EXAMPLES), "--rev", "3", "--json-only"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["summary"]["needs_handover"], ["I1"])

    def test_cli_compile_writes_artifact(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "artifact.json"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = main(["compile", str(EXAMPLES), "--rev", "3", "--out", str(out)])
            self.assertEqual(rc, 0)
            artifact = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(artifact["map_rev"], 3)
            self.assertTrue(artifact["closed_edges"])
            self.assertIn("pass", [s["name"] for s in artifact["statements"]])

    def test_cli_error_returns_2(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = main(["check", str(EXAMPLES), "--nodes", "G,NOPE,OUT"])
        self.assertEqual(rc, 2)
        self.assertIn("pathlang: 错误", err.getvalue())


if __name__ == "__main__":
    unittest.main()
