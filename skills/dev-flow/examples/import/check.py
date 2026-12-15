"""在隔离副本上验证订单导入行为和规格变化。默认只用 Python 标准库。"""

import argparse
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


def compare_rules(amount):
    for skip in (False, True):
        orders = {"A": 100}
        for round_name in ("首传", "重传"):
            try:
                added, skipped = import_orders(orders, [("B", 60), ("A", amount)], skip_identical=skip)
                outcome = f"新增 {added}、跳过 {skipped}"
            except ValueError as error:
                outcome = f"整批拒绝（{error}）"
            rule = "同额跳过" if skip else "拒绝重复"
            print(f"{rule} | {round_name} | {outcome} | {orders}")


def rehearse_archive(passed, use_cli):
    with tempfile.TemporaryDirectory() as tmp:
        def run(*args):
            subprocess.run(["openspec", *args], cwd=tmp, check=True,
                           env={**os.environ, "OPENSPEC_TELEMETRY": "0"})

        root = shutil.copytree(Path(__file__).with_name("openspec"), Path(tmp) / "openspec")
        change = "allow-mixed-orders"
        active = root / "changes" / change
        tasks = active / "tasks.md"
        baseline = root / "specs" / "import-orders" / "spec.md"
        delta_path = Path("specs/import-orders/spec.md")
        if use_cli:
            run("validate", "--specs", "--strict", "--no-interactive")
            run("validate", change, "--type", "change", "--strict", "--no-interactive")
        # 只标记实际通过的行为。任务描述变化后，先重新确认测试是否仍覆盖它。
        lines = tasks.read_text().splitlines()
        remaining = passed.copy()
        for index, line in enumerate(lines):
            if not line.strip() or line.startswith("#"):
                continue
            if not line.startswith(("- [ ] ", "- [x] ")) or line[6:] not in remaining:
                raise RuntimeError("未验证任务 " + line)
            remaining.remove(line[6:])
            lines[index] = "- [x] " + line[6:]
        if remaining:
            raise RuntimeError(f"未找到对应任务 {remaining}")
        tasks.write_text("\n".join(lines) + "\n")
        print("PASS 任务逐项核对", flush=True)
        if use_cli:
            run("archive", change, "--yes")
            run("validate", "--specs", "--strict", "--no-interactive")
        else:
            # 仅演练示例中这一条已知修改，保留其余要求。不是通用规格解析器。
            changed = "### Requirement: Import existing orders"
            keep = "### Requirement: Import new orders"
            original = baseline.read_text()
            delta = (active / delta_path).read_text()
            if original.count(changed) != 1 or original.count(keep) != 1 or delta.count(changed) != 1:
                raise RuntimeError("示例规格与预期不符")
            updated = original[:original.index(changed)] + delta[delta.index(changed):].rstrip()
            baseline.write_text(updated + "\n\n" + original[original.index(keep):])
            archive = root / "changes" / "archive"
            archive.mkdir(exist_ok=True)
            active.rename(archive / ("demo-" + change))
        archived = list((root / "changes" / "archive").glob("*-" + change))
        if active.exists() or len(archived) != 1:
            raise RuntimeError("活动变更未正确归档")
        spec = baseline.read_text()
        delta = (archived[0] / delta_path).read_text()
        for expected in ("返回新增 1、跳过 1", "返回金额冲突", "#### Scenario: New order"):
            if expected not in spec:
                raise RuntimeError("归档缺失行为 " + expected)
        if "返回重复错误" in spec or "返回新增 1、跳过 1" not in delta:
            raise RuntimeError("变更与基线不一致")
        print("PASS 已归档新规则，保留金额冲突和纯新单场景")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--compare", type=int, metavar="AMOUNT", help="试用不同规则，传入 A 的金额")
    modes.add_argument("--openspec", action="store_true", help="改用本机 OpenSpec CLI 验证和归档")
    args = parser.parse_args()
    if args.compare is not None:
        compare_rules(args.compare)
        raise SystemExit(0)
    if args.openspec and not shutil.which("openspec"):
        parser.error("找不到 openspec。去掉 --openspec 可运行标准库演练。")

    checks = {
        ImportExample.test_mixed_file_and_retry: "1.1 验证相同金额跳过并写入新单，重传时无重复写入。",
        ImportExample.test_unchanged_rules: "1.2 验证后出现的金额冲突仍阻止整批写入，并回归纯新单。",
    }
    passed = set()
    for check, description in checks.items():
        result = unittest.TextTestRunner(verbosity=2).run(ImportExample(check.__name__))
        if not result.wasSuccessful() or result.skipped or result.expectedFailures:
            raise SystemExit(1)
        passed.add(description)
    rehearse_archive(passed, args.openspec)
