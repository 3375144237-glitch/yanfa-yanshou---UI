#!/usr/bin/env python3
"""Check evidence completeness for a UI implementation run."""

import argparse
import hashlib
import json
from pathlib import Path


INSTRUCTION_STATES = {"read", "empty", "unavailable", "not_applicable"}


def _relative_file(root, value, label, errors):
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{label}: 路径未填写")
        return None
    path = Path(value)
    if path.is_absolute():
        errors.append(f"{label}: 请使用相对本地输出目录的路径")
        return None
    resolved = (root / path).resolve()
    if not resolved.is_relative_to(root.resolve()):
        errors.append(f"{label}: 路径不能指向本地输出目录之外")
        return None
    if not resolved.is_file():
        errors.append(f"{label}: 文件不存在：{value}")
        return None
    return resolved


def source_digest(root, files, errors):
    digest = hashlib.sha256()
    resolved_files = []
    if not isinstance(files, list) or not files:
        errors.append("final.source_files: 至少列出一个最终源码文件")
        return ""
    if not all(isinstance(value, str) for value in files):
        errors.append("final.source_files: 路径必须是字符串")
        return ""
    if len(set(files)) != len(files):
        errors.append("final.source_files: 路径必须唯一")
    for value in sorted(set(files)):
        path = _relative_file(root, value, f"源码 {value}", errors)
        if path is None:
            continue
        relative = path.relative_to(root.resolve()).as_posix()
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        resolved_files.append(relative)
    if len(resolved_files) != len(set(files)):
        errors.append("final.source_files: 路径必须唯一且全部存在")
    return digest.hexdigest()


def validate(data, root, stage):
    errors = []
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        return ["清单格式错误：schema_version 必须为 1"]

    design = data.get("design", {})
    if not isinstance(design, dict):
        return ["design: 必须是对象"]
    project_value = data.get("project_root")
    if not isinstance(project_value, str) or not project_value:
        errors.append("project_root: 填写相对清单目录的研发项目路径")
        project_root = root
    else:
        project_path = Path(project_value)
        if project_path.is_absolute():
            errors.append("project_root: 必须相对清单目录填写")
        project_root = (root / project_path).resolve()
        if not project_root.is_dir():
            errors.append("project_root: 研发项目目录不存在")
    for field in ("figma_url", "page", "version", "units"):
        if not isinstance(design.get(field), str) or not design[field].strip():
            errors.append(f"design.{field}: 必须填写真实设计依据")
    instructions = design.get("instructions", {})
    instruction_notes = design.get("instruction_notes", {})
    for name in ("comments", "annotations", "measurements"):
        if instructions.get(name) not in INSTRUCTION_STATES - {"not_read"}:
            errors.append(f"design.instructions.{name}: 当前为 {instructions.get(name)!r}；标记 read、empty、unavailable 或 not_applicable")
        elif instructions.get(name) == "unavailable" and not instruction_notes.get(name):
            errors.append(f"design.instruction_notes.{name}: 不可读取时说明工具或权限原因")

    inventory = design.get("inventory")
    if not isinstance(inventory, list) or not inventory or len(inventory) != design.get("node_count"):
        errors.append("design.inventory: 条目数必须与节点树核对后的 node_count 一致")
        inventory = inventory if isinstance(inventory, list) else []
    node_ids = set()
    for index, node in enumerate(inventory):
        label = f"design.inventory[{index}]"
        if not isinstance(node, dict) or not isinstance(node.get("id"), str) or not node["id"]:
            errors.append(f"{label}: 缺少设计节点 ID")
            continue
        if node["id"] in node_ids:
            errors.append(f"{label}: 重复节点 ID {node['id']}")
        node_ids.add(node["id"])
        for field in ("parent_id", "name", "visible", "kind", "design_status", "layout_status"):
            if field not in node:
                errors.append(f"{label}: 缺少 {field}")
        if node.get("design_status") not in {"read", "unavailable", "not_applicable"}:
            errors.append(f"{label}.design_status: 记录 read/unavailable/not_applicable")
        if node.get("layout_status") not in {"read", "unavailable", "not_applicable"}:
            errors.append(f"{label}.layout_status: 记录 read/unavailable/not_applicable")
        if not isinstance(node.get("visible"), bool):
            errors.append(f"{label}.visible: 必须记录 true 或 false")
        if node.get("design_status") == "read":
            bbox = node.get("bbox")
            if not isinstance(bbox, dict) or not all(isinstance(bbox.get(key), (int, float)) for key in ("x", "y", "width", "height")):
                errors.append(f"{label}.bbox: 记录实际读到的 x/y/width/height；不可读取时不要标 read")
        if node.get("layout_status") == "read" and not isinstance(node.get("layout"), dict):
            errors.append(f"{label}.layout: 记录实际读到的布局属性")
        if node.get("layout_status") == "read" and not node.get("layout"):
            errors.append(f"{label}.layout: 属性为空时标记 unavailable/not_applicable 并说明原因")
        if (node.get("design_status") != "read" or node.get("layout_status") != "read" or node.get("visible") is False) and not node.get("reason"):
            errors.append(f"{label}.reason: 未读取、不适用或隐藏排除项需说明原因")
    for node in inventory:
        if isinstance(node, dict) and node.get("parent_id") is not None and node.get("parent_id") not in node_ids:
            errors.append(f"design.inventory: 节点 {node.get('id')} 的父节点不在清单中")

    targets = data.get("targets")
    if not isinstance(targets, list) or not targets:
        errors.append("targets: 至少列出一个目标平台/状态")
        targets = targets if isinstance(targets, list) else []
    target_ids = set()
    for index, target in enumerate(targets):
        label = f"targets[{index}]"
        if not isinstance(target, dict):
            errors.append(f"{label}: 格式错误")
            continue
        for field in ("id", "platform", "device", "viewport", "states"):
            if not target.get(field):
                errors.append(f"{label}.{field}: 必须填写")
        if target.get("id") in target_ids:
            errors.append(f"{label}.id: 重复目标 ID")
        target_ids.add(target.get("id"))
        if not isinstance(target.get("states"), list) or not target["states"]:
            errors.append(f"{label}.states: 至少列出一个设计状态")

    if stage in {"implementation", "final"}:
        modules = data.get("modules")
        if not isinstance(modules, list) or not modules:
            errors.append("modules: 必须逐模块记录实现和运行对照")
            modules = modules if isinstance(modules, list) else []
        mapped_nodes = set()
        module_ids = set()
        for index, module in enumerate(modules):
            label = f"modules[{index}]"
            if not isinstance(module, dict):
                errors.append(f"{label}: 格式错误")
                continue
            if not module.get("id"):
                errors.append(f"{label}.id: 缺少模块 ID")
            elif module["id"] in module_ids:
                errors.append(f"{label}.id: 重复模块 ID")
            else:
                module_ids.add(module["id"])
            ids = module.get("design_node_ids", [])
            if not isinstance(ids, list) or not ids:
                errors.append(f"{label}.design_node_ids: 没有映射设计节点")
                ids = []
            if not all(isinstance(node_id, str) for node_id in ids):
                errors.append(f"{label}.design_node_ids: 节点 ID 必须是字符串")
            else:
                mapped_nodes.update(ids)
            status = module.get("status")
            if status not in {"complete", "blocked"}:
                errors.append(f"{label}.status: 标记 complete 或 blocked")
            if status == "blocked" and not module.get("reason"):
                errors.append(f"{label}.reason: 阻塞时说明原因")
            if status == "complete":
                source_files = module.get("source_files", [])
                if not source_files:
                    errors.append(f"{label}.source_files: 标记实际源码位置")
                for source in source_files:
                    _relative_file(project_root, source, f"{label} 源码", errors)
            comparison = module.get("comparison", {})
            if comparison.get("status") == "compared":
                _relative_file(root, comparison.get("evidence"), f"{label} 对照证据", errors)
                if not comparison.get("runtime") or not comparison.get("viewport"):
                    errors.append(f"{label}.comparison: 记录运行环境和视口")
                if status != "complete":
                    errors.append(f"{label}: 有运行对照结果时状态应为 complete")
            elif comparison.get("status") == "unavailable":
                if not comparison.get("reason"):
                    errors.append(f"{label}.comparison.reason: 说明无法运行/对照的原因")
                if status != "blocked":
                    errors.append(f"{label}: 无法运行对照时状态应为 blocked")
            else:
                errors.append(f"{label}.comparison.status: 标记 compared 或 unavailable")
        visible_ids = {node["id"] for node in inventory if isinstance(node, dict) and node.get("visible") is True and node.get("design_status") != "not_applicable"}
        missing = visible_ids - mapped_nodes
        if missing:
            errors.append("modules: 尚未映射可见设计节点 " + ", ".join(sorted(missing)))
        unknown = mapped_nodes - node_ids
        if unknown:
            errors.append("modules: 包含清单外的设计节点 " + ", ".join(sorted(unknown)))

    if stage == "final":
        final = data.get("final", {})
        if not isinstance(final, dict):
            return errors + ["final: 必须是对象"]
        if final.get("review_complete") is not True:
            errors.append("final.review_complete: 最终逐元素验收尚未确认完成")
        if final.get("retested_after_last_change") is not True:
            errors.append("final.retested_after_last_change: 最后一次 UI 修改后尚未重新验收")
        digest = source_digest(project_root, final.get("source_files", []), errors)
        if not digest or digest != final.get("source_sha256"):
            errors.append("final.source_sha256: 与当前源码不一致；记录最终哈希并重新验收")
        final_targets = final.get("targets", [])
        if not isinstance(final_targets, list):
            errors.append("final.targets: 必须是列表")
            final_targets = []
        final_ids = {item.get("target_id") for item in final_targets if isinstance(item, dict)}
        if final_ids != target_ids:
            errors.append("final.targets: 必须覆盖全部已声明目标 ID，且不能多报目标")
        for index, item in enumerate(final_targets):
            label = f"final.targets[{index}]"
            if item.get("status") == "verified":
                _relative_file(root, item.get("evidence"), f"{label} 验收证据", errors)
            elif item.get("status") == "unverified":
                if not item.get("reason"):
                    errors.append(f"{label}.reason: 未验收时说明原因")
            else:
                errors.append(f"{label}.status: 标记 verified 或 unverified")
        if not isinstance(final.get("unresolved"), list):
            errors.append("final.unresolved: 使用列表记录遗留问题/未验收范围")
            unresolved = []
        else:
            unresolved = final["unresolved"]
        unresolved_ids = set()
        for index, item in enumerate(unresolved):
            if not isinstance(item, dict) or not item.get("id") or not item.get("reason"):
                errors.append(f"final.unresolved[{index}]: 每项记录 id 和 reason")
                continue
            unresolved_ids.add(item["id"])
        blocked_ids = {module.get("id") for module in data.get("modules", [])
                       if isinstance(module, dict) and module.get("status") == "blocked"}
        if blocked_ids - unresolved_ids:
            errors.append("final.unresolved: 必须列出每个 blocked 模块 " + ", ".join(sorted(blocked_ids - unresolved_ids)))
        for field in ("repaired_issues_workbook", "acceptance_workbook"):
            _relative_file(root, final.get(field), f"final.{field}", errors)

    return errors


def main(argv=None):
    parser = argparse.ArgumentParser(description="检查 UI 还原流程的阶段清单和本地证据")
    parser.add_argument("--checklist", required=True, type=Path)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--stage", choices=("design", "implementation", "final"))
    action.add_argument("--print-source-hash", action="store_true", help="只计算 final.source_files 的当前哈希，不写文件")
    args = parser.parse_args(argv)
    checklist = args.checklist.resolve()
    try:
        data = json.loads(checklist.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        parser.exit(2, f"清单读取失败：{error}\n")
    if args.print_source_hash:
        errors = []
        project_root = (checklist.parent / data.get("project_root", ".")).resolve()
        digest = source_digest(project_root, data.get("final", {}).get("source_files", []), errors)
        if errors:
            parser.exit(2, "\n".join(errors) + "\n")
        print(digest)
        return 0
    try:
        errors = validate(data, checklist.parent, args.stage)
    except (TypeError, AttributeError, KeyError, ValueError) as error:
        parser.exit(2, f"清单字段类型错误：{error}\n")
    if errors:
        print(f"{args.stage} 门禁未通过：")
        for error in errors:
            print(f"- {error}")
        return 1
    print(f"{args.stage} 门禁通过；清单结构和引用文件已核对。视觉结论仍须以真实逐项对照为准。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
