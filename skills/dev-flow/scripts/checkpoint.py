"""管理一个 Dev Flow 任务的接力文件，不执行 Git 或业务操作。"""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import tempfile


STAGES = ("S1", "S2", "S3", "S4a", "S4b", "S5", "S6", "S8")
GATES = ("S2", "S4a", "S6")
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
        "repositories": [], "artifacts": {"worklog": "worklog.md"},
        "checkpoint": "需求读取", "next_action": "核对需求来源和现有行为", "blockers": [],
    }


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
        raise ValueError("审核点必须为 S2、S4a、S6")
    for gate, verdict in data["gates"].items():
        if verdict not in ("PENDING", "APPROVED", "WAIVED", "STALE"):
            raise ValueError(f"{gate} 审核状态无效")
        version = data["gate_versions"].get(gate)
        if verdict == "APPROVED" and not (isinstance(version, str) and version.strip()):
            raise ValueError(f"{gate} 缺少确认版本")
        if STAGES.index(stage) > STAGES.index(gate) and verdict not in ("APPROVED", "WAIVED"):
            raise ValueError(f"{gate} 未通过或未明确免审")
    if status == "WAITING_REVIEW" and data["gates"].get(stage) != "PENDING":
        raise ValueError("待审时应停在对应的待确认阶段")
    if status == "BLOCKED" and not data["blockers"]:
        raise ValueError("缺少阻塞原因")
    if status == "DONE":
        if stage != "S8" or data["blockers"] or data["checkpoint"] or data["next_action"]:
            raise ValueError("完成时应在 S8 并清空阻塞、断点和下一步")
    elif not data["checkpoint"].strip() or not data["next_action"].strip():
        raise ValueError("未完成任务需要断点和下一步")


def update(data, patch):
    if not isinstance(patch, dict) or "id" in patch or "worklog_sha256" in patch:
        raise ValueError("请仅传入需要更新的字段，不修改任务 ID 或工作记录摘要")
    previous = data["gates"].copy()
    for key, value in patch.items():
        if key in ("artifacts", "gates", "gate_versions") and isinstance(value, dict):
            for name, item in value.items():
                if item is None:
                    data[key].pop(name, None)
                else:
                    data[key][name] = item
        else:
            data[key] = value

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
    else:
        data = json.loads(state.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("状态应为 JSON 对象")
        if args.command == "save":
            validate(data)
            update(data, json.load(sys.stdin))

    validate(data)
    digest = sha256(log.read_bytes()).hexdigest()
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
    except (ValueError, OSError) as exc:
        sys.exit(f"接力记录错误: {exc}")
