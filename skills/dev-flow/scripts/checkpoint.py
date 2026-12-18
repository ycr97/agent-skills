"""管理一个 Dev Flow 任务的接力文件，仅在登记移除时只读核对 Git 工作树。"""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


STAGES = ("S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8")
GATES = ("S2", "S3", "S6")
MODES = ("standard", "autonomous", "light")
LOG = """# 当前工作记录

## 已确认决定与范围

## 切片进度与改动归属

## 验证证据与未验证范围

## 已否决方案与反例

## 当前问题与下一项验证
"""


def initial(task_id, mode):
    return {
        "id": task_id, "mode": mode, "stage": "S1", "status": "IN_PROGRESS",
        "gates": dict.fromkeys(GATES, "PENDING" if mode == "standard" else "WAIVED"),
        "gate_versions": {},
        "repositories": [], "cleanup": "SKIPPED", "artifacts": {"worklog": "worklog.md"},
        "checkpoint": "需求读取", "next_action": "核对需求来源和现有行为", "blockers": [],
    }


def cleanup_status(repositories):
    # 逐仓记录是唯一依据。部分清理时优先暴露尚待决定或延后的工作树。
    states = set()
    names = set()
    for repo in repositories:
        if not isinstance(repo, dict) or not isinstance(repo.get("worktree", {}), dict):
            raise ValueError("仓库及工作树记录必须为 JSON 对象")
        name = repo.get("name")
        if not isinstance(name, str) or not name.strip() or name != name.strip() or name in names:
            raise ValueError("仓库 name 必须非空、无首尾空格且唯一")
        names.add(name)
        tree = repo.get("worktree", {})
        if tree.get("created_by_task") is not True:
            if tree.get("cleanup", "SKIPPED") != "SKIPPED":
                raise ValueError("不能清理非本任务创建的工作树")
            continue
        path = tree.get("path")
        if repo.get("strategy") != "worktree" or not isinstance(path, str) or not Path(path).is_absolute():
            raise ValueError("本任务工作树缺少开发方式或绝对路径")
        state = tree.get("cleanup", "PENDING")
        if state not in ("PENDING", "DEFERRED", "KEPT", "REMOVED"):
            raise ValueError("工作树清理状态无效")
        states.add(state)
    return next((s for s in ("PENDING", "DEFERRED", "KEPT", "REMOVED") if s in states), "SKIPPED")


def verify_removed(repo):
    path = Path(repo["worktree"]["path"])
    try:
        path.lstat()
    except FileNotFoundError:
        pass
    else:
        raise ValueError(f"工作树路径仍存在：{path}")

    root = repo.get("path")
    if not isinstance(root, str) or not Path(root).is_absolute():
        raise ValueError("核实清理需要原仓绝对路径 path")
    result = subprocess.run(["git", "-C", root, "worktree", "list", "--porcelain", "-z"],
                            capture_output=True, timeout=10)
    # 使用 NUL 分隔的原始路径，避免空格、中文和 Git 路径转义影响比对。
    registered = {Path(os.fsdecode(field[9:])).resolve() for field in result.stdout.split(b"\0")
                  if field.startswith(b"worktree ")}
    if result.returncode or Path(root).resolve() not in registered:
        raise ValueError(f"无法核实原仓工作树列表：{root}，请延后清理")
    if path.resolve() in registered:
        raise ValueError(f"原仓仍登记该工作树：{path}")


def check_repositories(previous, current, removals, worklog):
    old = {repo["name"]: repo for repo in previous}
    new = {repo["name"]: repo for repo in current}
    if not isinstance(removals, dict) or old.keys() - new.keys() != removals.keys():
        raise ValueError("请保留全部仓库，范围缩减须用 remove_repositories 逐仓说明原因")
    for name, reason in removals.items():
        if not isinstance(reason, str) or not reason.strip() or reason.encode() not in worklog:
            raise ValueError(f"请在 worklog.md 记录移除 {name} 的原因")
    for name, repo in old.items():
        tree = repo.get("worktree", {})
        if tree.get("created_by_task") is not True:
            continue
        if name not in new:
            if tree.get("cleanup") not in ("REMOVED", "KEPT"):
                raise ValueError(f"{name} 仍有待处理工作树，不可移除仓库记录")
            continue
        updated = new[name].get("worktree", {})
        if (updated.get("created_by_task") is not True or updated.get("path") != tree["path"]
                or new[name].get("path") != repo.get("path")):
            raise ValueError(f"{name} 必须保留原仓及本任务工作树的路径与归属")
    for name, repo in new.items():
        if repo.get("worktree", {}).get("cleanup") == "REMOVED":
            prior = old.get(name, {}).get("worktree", {})
            if prior.get("created_by_task") is not True:
                raise ValueError(f"{name} 缺少本任务的建树记录")
            if prior.get("cleanup") != "REMOVED":
                verify_removed(repo)


def validate_submission(repo):
    choice = repo.get("submission")
    if choice == "LOCAL":
        return
    commit, push = repo.get("commit", {}), repo.get("push", {})
    name = repo.get("name", "仓库")
    if choice not in ("COMMIT", "PUSH"):
        raise ValueError(f"{name} 未记录提交选择")
    if not isinstance(commit, dict) or commit.get("status") != "DONE" or not commit.get("sha"):
        raise ValueError(f"{name} 缺少已完成的提交")
    if choice == "PUSH" and not (
        isinstance(push, dict) and push.get("status") == "DONE"
        and push.get("remote") and push.get("branch") and push.get("sha") == commit["sha"]
    ):
        raise ValueError(f"{name} 尚未核实目标分支已收到本次提交")


def validate(data):
    for key, default in initial("", "standard").items():
        if not isinstance(data.get(key), type(default)):
            raise ValueError(f"字段缺失或类型错误: {key}")
    stage, status = data["stage"], data["status"]
    if not data["id"].strip() or data["mode"] not in MODES or stage not in STAGES:
        raise ValueError("核对任务 ID、模式与阶段")
    if data["artifacts"].get("worklog") != "worklog.md":
        raise ValueError("缺少 worklog.md 索引")
    if status not in ("IN_PROGRESS", "WAITING_REVIEW", "BLOCKED", "DONE"):
        raise ValueError("未知任务状态")
    if set(data["gates"]) != set(GATES):
        raise ValueError("审核点必须为 S2、S3、S6")
    for gate, verdict in data["gates"].items():
        if verdict not in ("PENDING", "APPROVED", "WAIVED", "STALE"):
            raise ValueError(f"{gate} 审核状态无效")
        version = data["gate_versions"].get(gate)
        if verdict == "APPROVED" and not (isinstance(version, str) and version.strip()):
            raise ValueError(f"{gate} 缺少确认版本")
        if STAGES.index(stage) > STAGES.index(gate) and verdict not in ("APPROVED", "WAIVED"):
            raise ValueError(f"{gate} 未通过或未明确免审")
    cleanup = cleanup_status(data["repositories"])
    if data["cleanup"] != cleanup:
        raise ValueError("清理状态与逐仓记录不一致")
    for repo in data["repositories"]:
        tree = repo.get("worktree", {})
        if stage in ("S5", "S6", "S7", "S8") and repo.get("strategy") == "worktree":
            if tree.get("created_by_task") is not True:
                raise ValueError("新建工作树需记录实际路径和归属，复用已有工作树请用 reuse")
        if stage != "S8" and tree.get("cleanup") == "REMOVED":
            raise ValueError("仅 S8 可记录本次工作树已移除")
        if stage in ("S7", "S8"):
            validate_submission(repo)
    if stage == "S8" and cleanup == "SKIPPED":
        raise ValueError("没有本任务创建的工作树，跳过 S8")
    pending = cleanup if stage == "S8" else data["gates"].get(stage)
    if status == "WAITING_REVIEW" and pending != "PENDING":
        raise ValueError("待审时应停在对应的待确认阶段")
    if status == "BLOCKED" and not data["blockers"]:
        raise ValueError("缺少阻塞原因")
    if status == "DONE":
        final_stage = "S7" if cleanup == "SKIPPED" else "S8"
        if stage != final_stage or cleanup == "PENDING":
            raise ValueError(f"请在 {final_stage} 完成收尾并记录工作树去留")
        if data["blockers"] or data["checkpoint"] or data["next_action"]:
            raise ValueError("完成时应清空阻塞、断点和下一步")
    elif not data["checkpoint"].strip() or not data["next_action"].strip():
        raise ValueError("未完成任务需要断点和下一步")


def update(data, patch, worklog):
    if not isinstance(patch, dict) or "id" in patch or "worklog_sha256" in patch:
        raise ValueError("请仅传入需要更新的字段，不修改任务 ID 或工作记录摘要")
    if patch.get("stage") == "S8" and data["stage"] not in ("S7", "S8"):
        raise ValueError("先完成 S7 归档与发布检查，再处理工作树")
    previous = data["gates"].copy()
    repositories = data["repositories"]
    preparing = data["stage"] in ("S1", "S2", "S3")
    removals = patch.pop("remove_repositories", {})
    for key, value in patch.items():
        if key in ("artifacts", "gates", "gate_versions") and isinstance(value, dict):
            for name, item in value.items():
                if item is None:
                    data[key].pop(name, None)
                else:
                    data[key][name] = item
        else:
            data[key] = value

    if ("repositories" in patch or removals) and isinstance(data["repositories"], list):
        data["cleanup"] = cleanup_status(data["repositories"])
        # 方案草拟期可调整候选仓库；重审时仍要保护已有开发现场。
        if (not preparing or data["stage"] not in ("S1", "S2", "S3") or removals
                or any(r.get("base_commit") or r.get("worktree") or r.get("submission") for r in repositories)):
            check_repositories(repositories, data["repositories"], removals, worklog)

    gates, versions = data["gates"], data["gate_versions"]
    if not isinstance(gates, dict) or not isinstance(versions, dict):
        raise ValueError("gates 和 gate_versions 必须为 JSON 对象")
    for gate in GATES:
        if gates.get(gate) != "APPROVED":
            versions.pop(gate, None)
        elif previous[gate] != "APPROVED" and gate not in patch.get("gate_versions", {}):
            # 旧记录可能残留上次审核版本，不能作为本次确认的依据。
            raise ValueError(f"{gate} 通过审核时必须同时提供确认版本")

    stage = data["stage"]
    if data["status"] == "WAITING_REVIEW" and stage in GATES and gates.get(stage) == "STALE":
        gates[stage] = "PENDING"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("init", "show", "save"):
        cmd = commands.add_parser(name)
        cmd.add_argument("directory", type=Path)
        if name == "init":
            cmd.add_argument("--mode", choices=MODES, default="standard")
    args = parser.parse_args()
    directory = args.directory.resolve()
    state = directory / "status.json"
    log = directory / "worklog.md"

    if args.command == "init":
        directory.mkdir(parents=True, exist_ok=True)
        if state.exists() or state.is_symlink():
            raise ValueError("已有状态，请先核对，不可覆盖")
        with log.open("x", encoding="utf-8") as stream:
            stream.write(LOG)
        data = initial(directory.name, args.mode)
        worklog = log.read_bytes()
    else:
        data = json.loads(state.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("状态应为 JSON 对象")
        worklog = log.read_bytes()
        if args.command == "save":
            validate(data)
            update(data, json.load(sys.stdin), worklog)

    validate(data)
    for repo in data["repositories"]:
        tree = repo.get("worktree", {})
        if tree.get("created_by_task") is True:
            path = Path(tree["path"]).resolve()
            if path == directory or path in directory.parents:
                raise ValueError("接力记录必须放在本任务创建的工作树之外")
    digest = sha256(worklog).hexdigest()
    if args.command == "show":
        if data.get("worklog_sha256", digest) != digest:
            raise ValueError("工作记录与断点不同步，先对照实际变更核实，勿直接推进")
    else:
        data["worklog_sha256"] = digest

    output = json.dumps(data, ensure_ascii=False, indent=2)
    if args.command != "show":
        # 同目录替换，写入中断时保留上一个完整状态。
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as tmp:
            pending = Path(tmp.name)
        try:
            pending.write_text(output + "\n", encoding="utf-8")
            os.replace(pending, state)
        finally:
            pending.unlink(missing_ok=True)
    print(output)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        sys.exit(f"接力记录错误: {exc}")
