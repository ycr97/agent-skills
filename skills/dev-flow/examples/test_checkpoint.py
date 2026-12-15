"""在独立进程之间交接任务，只写临时目录。"""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


TOOL = Path(__file__).resolve().parents[1] / "scripts" / "checkpoint.py"


class CheckpointTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.task = Path(root.name) / "订单补传"
        self.state = self.task / "status.json"
        self.log = self.task / "worklog.md"
        self.call("init")

    def call(self, action, patch=None, error=False):
        result = subprocess.run(
            [sys.executable, "-I", "-S", str(TOOL), action, str(self.task)],
            cwd=self.task.parent, input=json.dumps(patch), capture_output=True, text=True,
        )
        if error:
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("Traceback", result.stderr)
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_interrupted_save_and_resume(self):
        original = self.state.read_bytes()
        self.log.write_text("T1 已验证，T2 待查尾行冲突。", encoding="utf-8")
        self.call("show", error=True)
        self.call("init", error=True)
        self.assertEqual(original, self.state.read_bytes())
        self.assertIn("T2", self.log.read_text(encoding="utf-8"))
        self.call("save", {"stage": "S2", "status": "WAITING_REVIEW",
                           "checkpoint": "需求 v1", "next_action": "等待需求审核"})
        self.assertEqual(self.call("show")["status"], "WAITING_REVIEW")

    def test_review_and_changed_requirement(self):
        self.call("save", {"stage": "S3"}, error=True)
        self.call("save", {"stage": "S3", "gates": {"S2": "APPROVED"}}, error=True)
        self.call("save", {"stage": "S4a", "gates": {"S2": "APPROVED"},
                           "gate_versions": {"S2": "需求 v1"}})
        self.call("save", {"stage": "S4b", "gates": {"S4a": "APPROVED"},
                           "gate_versions": {"S4a": "方案 v1"},
                           "checkpoint": "T2", "next_action": "验证尾行冲突"})
        self.assertEqual(self.call("show")["checkpoint"], "T2")
        self.call("save", {"stage": "S8"}, error=True)
        self.call("save", {"stage": "S2", "gates": {"S2": "STALE", "S4a": "STALE"},
                           "checkpoint": "需求变化", "next_action": "重审异额处理"})
        self.call("save", {"stage": "S4b"}, error=True)
        self.assertEqual(self.call("show")["stage"], "S2")

    def test_resubmit_only_current_stale_gate(self):
        self.call("save", {"stage": "S2", "gates": {"S2": "STALE", "S4a": "STALE"}})
        waiting = self.call("save", {"stage": "S2", "status": "WAITING_REVIEW"})
        self.assertEqual(waiting["gates"]["S2"], "PENDING")
        self.assertEqual(waiting["gates"]["S4a"], "STALE")
        self.call("save", {"gates": {"S2": "WAIVED"}}, error=True)
        self.call("save", {"gates": {"S2": "APPROVED"}, "gate_versions": {"S2": "需求 v2"}},
                  error=True)
        self.assertEqual(self.call("show"), waiting)

    def test_reapproval_requires_explicit_version(self):
        self.call("save", {"stage": "S4b", "gates": {"S2": "APPROVED", "S4a": "APPROVED"},
                           "gate_versions": {"S2": "需求 v1", "S4a": "方案 v1"}})
        stale = self.call("save", {"stage": "S4a", "gates": {"S4a": "STALE"}})
        self.assertEqual(stale["gate_versions"], {"S2": "需求 v1"})
        self.call("save", {"status": "WAITING_REVIEW"})
        approval = {"stage": "S4b", "status": "IN_PROGRESS", "gates": {"S4a": "APPROVED"}}
        self.call("save", approval, error=True)
        result = self.call("save", dict(approval, gate_versions={"S4a": "方案 v2"}))
        self.assertEqual(result["gate_versions"], {"S2": "需求 v1", "S4a": "方案 v2"})

    def test_legacy_pending_version_cannot_approve(self):
        # 旧版任务可能在待审时仍带有上一次的版本。
        legacy = self.call("show")
        legacy["gate_versions"]["S2"] = "需求 v1"
        self.state.write_text(json.dumps(legacy), encoding="utf-8")
        self.call("save", {"stage": "S3", "gates": {"S2": "APPROVED"}}, error=True)
        self.assertEqual(self.call("show"), legacy)

    def test_blocked_and_done(self):
        waived = {"S2": "WAIVED", "S4a": "WAIVED", "S6": "WAIVED"}
        self.call("save", {"mode": "autonomous", "stage": "S6", "gates": waived,
                           "status": "BLOCKED", "blockers": ["缺少团队审查"],
                           "checkpoint": "S6", "next_action": "补跑团队审查"})
        closed = {"stage": "S8", "status": "DONE", "checkpoint": "", "next_action": ""}
        self.call("save", closed, error=True)
        self.assertEqual(self.call("show")["status"], "BLOCKED")
        self.call("save", dict(closed, blockers=[]))
        self.assertEqual(self.call("show")["status"], "DONE")

    def test_damaged_file_is_preserved(self):
        self.state.write_bytes(b'{"stage":')
        self.call("show", error=True)
        self.call("save", {}, error=True)
        self.assertEqual(self.state.read_bytes(), b'{"stage":')

    def test_parallel_task_ids_and_modes(self):
        for mode in ("light", "autonomous"):
            other = self.task.parent / mode
            subprocess.run([sys.executable, str(TOOL), "init", str(other), "--mode", mode],
                           check=True, capture_output=True)
            status = json.loads((other / "status.json").read_text(encoding="utf-8"))
            self.assertEqual(status["id"], mode)
            self.assertEqual(set(status["gates"].values()), {"WAIVED"})
        self.assertEqual(set(self.call("show")["gates"].values()), {"PENDING"})


if __name__ == "__main__":
    unittest.main()
