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
        self.call("save", {"stage": "S3", "gates": {"S2": "APPROVED"},
                           "gate_versions": {"S2": "需求 v1"}})
        self.call("save", {"stage": "S4"}, error=True)
        self.call("save", {"stage": "S4", "gates": {"S3": "APPROVED"},
                           "gate_versions": {"S3": "方案 v1"}})
        self.call("save", {"stage": "S5",
                           "checkpoint": "T2", "next_action": "验证尾行冲突"})
        self.assertEqual(self.call("show")["checkpoint"], "T2")
        self.call("save", {"stage": "S7"}, error=True)
        self.call("save", {"stage": "S2", "gates": {"S2": "STALE", "S3": "STALE"},
                           "checkpoint": "需求变化", "next_action": "重审异额处理"})
        self.call("save", {"stage": "S5"}, error=True)
        self.assertEqual(self.call("show")["stage"], "S2")

    def test_resubmit_only_current_stale_gate(self):
        self.call("save", {"stage": "S2", "gates": {"S2": "STALE", "S3": "STALE"}})
        waiting = self.call("save", {"stage": "S2", "status": "WAITING_REVIEW"})
        self.assertEqual(waiting["gates"]["S2"], "PENDING")
        self.assertEqual(waiting["gates"]["S3"], "STALE")
        self.call("save", {"gates": {"S2": "WAIVED"}}, error=True)
        self.call("save", {"gates": {"S2": "APPROVED"}, "gate_versions": {"S2": "需求 v2"}},
                  error=True)
        self.assertEqual(self.call("show"), waiting)

    def test_reapproval_requires_explicit_version(self):
        self.call("save", {"stage": "S5", "gates": {"S2": "APPROVED", "S3": "APPROVED"},
                           "gate_versions": {"S2": "需求 v1", "S3": "方案 v1"}})
        stale = self.call("save", {"stage": "S3", "gates": {"S3": "STALE"}})
        self.assertEqual(stale["gate_versions"], {"S2": "需求 v1"})
        self.call("save", {"status": "WAITING_REVIEW"})
        approval = {"stage": "S5", "status": "IN_PROGRESS", "gates": {"S3": "APPROVED"}}
        self.call("save", approval, error=True)
        result = self.call("save", dict(approval, gate_versions={"S3": "方案 v2"}))
        self.assertEqual(result["gate_versions"], {"S2": "需求 v1", "S3": "方案 v2"})

    def test_legacy_pending_version_cannot_approve(self):
        # 旧版任务可能在待审时仍带有上一次的版本。
        legacy = self.call("show")
        legacy["gate_versions"]["S2"] = "需求 v1"
        self.state.write_text(json.dumps(legacy), encoding="utf-8")
        self.call("save", {"stage": "S3", "gates": {"S2": "APPROVED"}}, error=True)
        self.assertEqual(self.call("show"), legacy)

    def test_blocked_and_done(self):
        waived = {"S2": "WAIVED", "S3": "WAIVED", "S6": "WAIVED"}
        self.call("save", {"mode": "autonomous", "stage": "S6", "gates": waived,
                           "status": "BLOCKED", "blockers": ["缺少团队审查"],
                           "checkpoint": "S6", "next_action": "补跑团队审查"})
        closed = {"stage": "S7", "status": "DONE", "checkpoint": "", "next_action": ""}
        self.call("save", closed, error=True)
        self.assertEqual(self.call("show")["status"], "BLOCKED")
        self.call("save", dict(closed, blockers=[]))
        self.assertEqual(self.call("show")["cleanup"], "SKIPPED")

    def test_push_retry_preserves_successful_repository(self):
        first = {"name": "api", "submission": "PUSH", "commit": {"status": "DONE", "sha": "abc"},
                 "push": {"status": "DONE", "remote": "origin", "branch": "feature/api", "sha": "abc"}}
        second = {"name": "app", "submission": "PUSH", "commit": {"status": "DONE", "sha": "def"},
                  "push": {"status": "FAILED", "remote": "origin", "branch": "feature/app"}}
        self.call("save", {"stage": "S6", "gates": dict.fromkeys(("S2", "S3", "S6"), "WAIVED"),
                           "status": "BLOCKED", "blockers": ["app 推送失败"],
                           "repositories": [first, second]})
        resume = {"stage": "S7", "status": "IN_PROGRESS", "blockers": []}
        blocked = self.state.read_bytes()
        for incomplete in ([first], [], [first, first]):
            self.call("save", dict(resume, repositories=incomplete), error=True)
            self.assertEqual(self.state.read_bytes(), blocked)
        self.call("save", resume, error=True)
        repos = self.call("show")["repositories"]
        repos[1]["push"].update(status="DONE", sha="wrong")
        self.call("save", dict(resume, repositories=repos), error=True)
        repos[1]["push"]["sha"] = "def"
        saved = self.call("save", dict(resume, repositories=repos))
        self.assertEqual(saved["repositories"][0], first)

    def test_scope_change(self):
        first, second = {"name": "api"}, {"name": "app"}
        self.call("save", {"stage": "S3", "gates": {"S2": "WAIVED"}, "repositories": [second]})
        self.call("save", {"repositories": [first]})
        self.call("save", {"stage": "S4", "gates": {"S2": "WAIVED", "S3": "WAIVED"},
                           "repositories": [first]})
        self.call("save", {"repositories": [first, first]}, error=True)
        self.call("save", {"repositories": [second, first]})
        self.call("save", {"repositories": [first], "remove_repositories": {"app": " "}}, error=True)
        reason = "确认本期只改 API"
        self.call("save", {"repositories": [first], "remove_repositories": {"app": reason}}, error=True)
        self.log.write_text(reason, encoding="utf-8")
        saved = self.call("save", {"repositories": [first], "remove_repositories": {"app": reason}})
        self.assertEqual(saved["repositories"], [first])
        self.assertNotIn("remove_repositories", saved)

    def original_repo(self, name):
        path = self.task.parent / ("原仓 " + name)
        subprocess.run(["git", "init", "-q", str(path)], check=True)
        return str(path)

    def test_deferred_cleanup_after_delivery(self):
        target = self.task.parent / "工作树 app"
        tree = {"path": str(target), "created_by_task": True, "cleanup": "PENDING"}
        repo = {"name": "app", "path": self.original_repo("app"),
                "strategy": "worktree", "worktree": tree, "submission": "LOCAL"}
        self.call("save", {"stage": "S7", "gates": dict.fromkeys(("S2", "S3", "S6"), "WAIVED"),
                           "repositories": [repo]})
        done = {"status": "DONE", "checkpoint": "", "next_action": ""}
        self.call("save", done, error=True)
        self.call("save", {"stage": "S8", "status": "WAITING_REVIEW"})
        self.call("save", done, error=True)
        tree["cleanup"] = "DEFERRED"
        self.call("save", dict(done, repositories=[repo]))
        self.assertEqual(self.call("show")["cleanup"], "DEFERRED")
        before = self.state.read_bytes()
        self.log.write_text("app 范围缩减", encoding="utf-8")
        self.call("save", {"stage": "S6", "status": "IN_PROGRESS", "checkpoint": "调整范围",
                           "next_action": "复查", "repositories": [],
                           "remove_repositories": {"app": "app 范围缩减"}}, error=True)
        tree["cleanup"] = "REMOVED"
        target.mkdir()
        self.call("save", {"repositories": [repo]}, error=True)
        self.call("save", {"repositories": [dict(repo, worktree=dict(tree, path=str(target)+'2'))]}, error=True)
        target.rmdir()
        # 模拟目录已丢失但 Git 仍登记工作树，不能仅凭路径不存在就认定清理完成。
        entry = Path(repo["path"]) / ".git" / "worktrees" / "test"
        entry.mkdir(parents=True)
        (entry / "gitdir").write_text(str(target / ".git") + "\n", encoding="utf-8")
        (entry / "HEAD").write_text("ref: refs/heads/test\n", encoding="utf-8")
        self.call("save", {"repositories": [repo]}, error=True)
        entry.rename(self.task.parent / "旧登记")
        original = Path(repo["path"])
        original.rename(original.with_name("offline"))
        self.call("save", {"repositories": [repo]}, error=True)
        original.with_name("offline").rename(original)
        self.assertEqual(self.state.read_bytes(), before)
        saved = self.call("save", {"repositories": [repo]})
        original.rename(original.with_name("offline"))
        self.call("save", {"repositories": [repo]})
        self.assertEqual((saved["status"], saved["cleanup"]), ("DONE", "REMOVED"))

    def test_reused_tree_is_not_a_cleanup_target(self):
        tree = {"path": "/tmp/existing/app", "created_by_task": False, "cleanup": "SKIPPED"}
        repo = {"name": "app", "strategy": "reuse", "worktree": tree, "submission": "COMMIT",
                "commit": {"status": "DONE", "sha": "abc"}}
        self.call("save", {"stage": "S7", "gates": dict.fromkeys(("S2", "S3", "S6"), "WAIVED"),
                           "repositories": [repo]})
        self.call("save", {"stage": "S8", "status": "WAITING_REVIEW"}, error=True)
        tree["cleanup"] = "REMOVED"
        self.call("save", {"repositories": [repo]}, error=True)
        self.assertEqual(self.call("show")["cleanup"], "SKIPPED")

    def test_protect_handoff_and_handle_partial_cleanup(self):
        gates = dict.fromkeys(("S2", "S3", "S6"), "WAIVED")
        repos = [{"name": name, "path": self.original_repo(name), "strategy": "worktree", "submission": "LOCAL",
                  "worktree": {"path": str(self.task.parent / name), "created_by_task": True,
                               "cleanup": "PENDING"}} for name in ("api", "app")]
        original = repos[0]["worktree"]["path"]
        repos[0]["worktree"]["path"] = str(self.task.parent)
        self.call("save", {"stage": "S7", "gates": gates, "repositories": repos}, error=True)
        repos[0]["worktree"]["path"] = original
        self.call("save", {"stage": "S7", "gates": gates, "repositories": repos})
        repos[0]["worktree"]["cleanup"] = "REMOVED"
        self.call("save", {"repositories": repos}, error=True)
        saved = self.call("save", {"stage": "S8", "repositories": repos})
        self.assertEqual(saved["cleanup"], "PENDING")
        repos[1]["worktree"]["cleanup"] = "KEPT"
        saved = self.call("save", {"repositories": repos, "status": "DONE",
                                   "checkpoint": "", "next_action": ""})
        self.assertEqual(saved["cleanup"], "KEPT")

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
