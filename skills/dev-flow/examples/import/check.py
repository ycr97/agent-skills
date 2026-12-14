"""在隔离副本演练预期变化、行为验证和可选的 OpenSpec 归档。"""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


def import_orders(existing, rows, *, skip_identical):
    # 纯内存示例。先检查金额冲突，避免在发现冲突前写入新单。
    if any(key in existing and existing[key] != value for key, value in rows):
        raise ValueError("金额冲突")
    additions = {key: value for key, value in rows if key not in existing}
    skipped = len(rows) - len(additions)
    if skipped and not skip_identical:
        raise ValueError("重复")
    existing.update(additions)
    return len(additions), skipped


class ImportExample(unittest.TestCase):
    def test_mixed_file_and_retry(self):
        orders = {"A": 100}
        rows = [("A", 100), ("B", 60)]
        with self.assertRaisesRegex(ValueError, "重复"):
            import_orders(orders, rows, skip_identical=False)
        self.assertEqual(orders, {"A": 100})
        first = import_orders(orders, rows, skip_identical=True)
        self.assertEqual(first, (1, 1))
        retry = import_orders(orders, rows, skip_identical=True)
        self.assertEqual(retry, (0, 2))
        self.assertEqual(orders, {"A": 100, "B": 60})
        print(f"混合文件原先整批拒绝。按（新增，跳过）统计，首次 {first}，重传 {retry}，最终 {orders}", flush=True)

    def test_unchanged_rules(self):
        for skip in (False, True):
            orders = {"A": 100}
            with self.assertRaisesRegex(ValueError, "金额冲突"):
                import_orders(orders, [("B", 60), ("A", 120)], skip_identical=skip)
            self.assertEqual(orders, {"A": 100})
            self.assertEqual(import_orders(orders, [("B", 60)], skip_identical=skip), (1, 0))
            self.assertEqual(orders, {"A": 100, "B": 60})


def rehearse_archive():
    if not shutil.which("openspec"):
        print("NOT_RUN OpenSpec 归档演练（未找到 openspec）")
        return

    with tempfile.TemporaryDirectory() as tmp:
        def run(*args):
            subprocess.run(["openspec", *args], cwd=tmp, check=True,
                           env={**os.environ, "OPENSPEC_TELEMETRY": "0"})

        root = shutil.copytree(Path(__file__).with_name("openspec"), Path(tmp) / "openspec")
        change = "allow-mixed-orders"
        active = root / "changes" / change
        tasks = active / "tasks.md"
        run("validate", "--specs", "--strict", "--no-interactive")
        tasks.write_text(tasks.read_text().replace("- [ ]", "- [x]"))
        run("validate", change, "--type", "change", "--strict", "--no-interactive")
        run("archive", change, "--yes")
        run("validate", "--specs", "--strict", "--no-interactive")
        archived = list((root / "changes" / "archive").glob("*-" + change))
        if active.exists() or len(archived) != 1:
            raise RuntimeError("活动变更未正确归档")
        spec = (root / "specs" / "import-orders" / "spec.md").read_text()
        delta = (archived[0] / "specs" / "import-orders" / "spec.md").read_text()
        for expected in ("返回新增 1、跳过 1", "返回金额冲突", "#### Scenario: New order"):
            if expected not in spec:
                raise RuntimeError("归档缺失行为 " + expected)
        if "返回重复错误" in spec or "返回新增 1、跳过 1" not in delta:
            raise RuntimeError("变更与基线不一致")
        print("PASS 已归档新规则，保留金额冲突和纯新单场景")


if __name__ == "__main__":
    result = unittest.main(verbosity=2, exit=False)
    if not result.result.wasSuccessful():
        raise SystemExit(1)
    rehearse_archive()
