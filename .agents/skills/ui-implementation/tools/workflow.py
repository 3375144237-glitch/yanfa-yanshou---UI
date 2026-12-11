"""Evidence, source snapshots and derived decisions shared by both UI skills.

This is an audit trail, not a trusted execution sandbox or a visual oracle.
Only the report command writes final workbooks. Raw checks never set a parent
completion flag or directly close a finding.
"""
import hashlib
import json
from pathlib import Path

from design_contract import (REVIEW_CHECKS, _relative_file,
                             _xlsx_repair_table, _xlsx_sheet_names, validate_design)

VERSION = 4
METHOD = "aligned-rgb-mae-v1"
DEVICES = {"IOS", "安卓", "鸿蒙", "PAD", "PC"}
PRIORITIES = {"待评估", "P0", "P1", "P2", "P3"}
_READ_CACHE = None  # Only lives for one assessment, never across source changes.


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def issue_id(target, state, node, check):
    # Never use pixel coordinates, current measurements or prose as identity.
    return "UI-" + sha(canonical([target, state, node, check]))[:16]


def project_root(data, output):
    return (output / data["project_root"]).resolve()


def index_scope(data):
    pages = {item["id"]: item for item in data.get("pages", [])}
    targets = {item["id"]: item for item in data.get("targets", [])}
    nodes = {item["id"]: item for item in data["design"]["inventory"]}
    return pages, targets, nodes


def page_sources(data, page_id):
    files = {file for module in data.get("modules", []) if module.get("page_id") == page_id
             for file in module.get("source_files", [])}
    for component in data.get("components", []):
        if any(item.get("page_id") == page_id for item in component.get("instances", [])):
            files.update(component.get("source_files", []))
    return sorted(files)


def all_sources(data):
    return sorted({file for page in data.get("pages", []) for file in page_sources(data, page["id"])})


def dependencies_for(data, page_id, node_id):
    if node_id == "@page":
        return page_sources(data, page_id)
    files = {file for module in data.get("modules", [])
             if module.get("page_id") == page_id and node_id in module.get("design_node_ids", [])
             for file in module.get("source_files", [])}
    for component in data.get("components", []):
        if any(instance.get("page_id") == page_id and node_id in instance.get("node_ids", [])
               for instance in component.get("instances", [])):
            files.update(component.get("source_files", []))
    return sorted(files)


def condition(data, target_id, state_id):
    target = next(item for item in data["targets"] if item["id"] == target_id)
    if state_id not in {item["id"] for item in target["states"]}:
        raise ValueError("未声明的交互状态")
    return {"page_id": target["page_id"], "target_id": target_id, "state_id": state_id,
            "design_version": data["design"]["version"], "units": data["design"]["units"],
            **{key: target[key] for key in ("platform", "device", "viewport", "runtime", "data_id")}}


def snapshot_sources(data, output):
    root = project_root(data, output)
    files = {}
    for file in all_sources(data):
        path = _relative_file(root, file, "source", errors := [])
        if errors:
            raise ValueError("; ".join(errors))
        # The output tree and installed tooling cannot count as product changes.
        if path.is_relative_to(output.resolve()) or {".agents", ".git"}.intersection(Path(file).parts):
            raise ValueError("源码依赖不能包含报告、输出目录或 Skill 工具")
        files[file] = sha(path.read_bytes())
    if not files:
        raise ValueError("缺少真实产品源码依赖")
    snapshot_id = sha(canonical(files))
    folder = output / "source-snapshots" / snapshot_id
    for file in files:
        destination = folder / "files" / file
        if destination.exists() and sha(destination.read_bytes()) != files[file]:
            raise ValueError("源码快照已被改写")
        if not destination.exists():
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes((root / file).read_bytes())
    write_json(folder / "snapshot.json", {"files": files, "id": snapshot_id})
    return f"source-snapshots/{snapshot_id}/snapshot.json"


def load_snapshot(output, reference, errors):
    cache_key = ("snapshot", str(output), reference)
    if _READ_CACHE is not None and cache_key in _READ_CACHE:
        return _READ_CACHE[cache_key]
    before_errors = len(errors)
    path = _relative_file(output, reference, "source_snapshot", errors)
    if path is None:
        return {}
    snapshot = read_json(path)
    files = snapshot.get("files", {})
    if not files or sha(canonical(files)) != snapshot.get("id"):
        errors.append("源码快照清单哈希不一致")
    for file, digest in files.items():
        copy = _relative_file(path.parent / "files", file, "source_snapshot.files", errors)
        if copy and sha(copy.read_bytes()) != digest:
            errors.append(f"源码快照内容被改写：{file}")
    if _READ_CACHE is not None and len(errors) == before_errors:
        _READ_CACHE[cache_key] = files
    return files


def image_metrics(design_path, actual_path):
    from PIL import Image, ImageChops, ImageStat
    with Image.open(design_path) as left, Image.open(actual_path) as right:
        left.load()
        right.load()
        if left.size != right.size:
            raise ValueError("设计和运行裁片必须同尺寸；禁止拉伸图片消除差异")
        if left.width < 2 or left.height < 2:
            raise ValueError("裁片尺寸过小")
        def rgb(image):
            background = Image.new("RGBA", image.size, "white")
            return Image.alpha_composite(background, image.convert("RGBA")).convert("RGB")
        difference = ImageChops.difference(rgb(left), rgb(right))
        mae = sum(ImageStat.Stat(difference).mean) / 3
        # An alert to inspect, never an automatic matched decision.
        red, green, blue = difference.split()
        maximum = ImageChops.lighter(ImageChops.lighter(red, green), blue)
        changed = sum(maximum.histogram()[9:]) / (left.width * left.height)
        return {"mae": mae, "changed_ratio": changed,
                "candidate": mae > 1 or changed > 0.02, "size": list(left.size)}


def make_pair(design_path, actual_path, destination):
    from PIL import Image, ImageDraw, ImageFont
    with Image.open(design_path) as left, Image.open(actual_path) as right:
        width, height = left.size
        pair = Image.new("RGB", (width * 2 + 12, height + 30), "#eef2f6")
        pair.paste(left.convert("RGB"), (0, 30))
        pair.paste(right.convert("RGB"), (width + 12, 30))
        draw = ImageDraw.Draw(pair)
        font = ImageFont.load_default()
        draw.text((6, 8), "DESIGN", fill="black", font=font)
        draw.text((width + 18, 8), "ACTUAL", fill="black", font=font)
        pair.save(destination)


def compare(data, output, target_id, state_id, node_id, design, actual, source_snapshot=None):
    cond = condition(data, target_id, state_id)
    pages, _, _ = index_scope(data)
    if node_id != "@page" and node_id not in pages[cond["page_id"]]["node_ids"]:
        raise ValueError("节点不在目标页面范围中")
    design_path = _relative_file(output, design, "design", errors := [])
    actual_path = _relative_file(output, actual, "actual", errors)
    if errors:
        raise ValueError("; ".join(errors))
    metrics = image_metrics(design_path, actual_path)
    reference = source_snapshot or snapshot_sources(data, output)
    files = load_snapshot(output, reference, errors)
    if errors:
        raise ValueError("; ".join(errors))
    dependencies = dependencies_for(data, cond["page_id"], node_id)
    if not set(dependencies).issubset(files):
        raise ValueError("源码快照未覆盖目标页及公共组件依赖")
    record = {"schema_version": VERSION, "method": METHOD, "condition": cond,
              "node_id": node_id, "source_snapshot": reference,
              "source_files": dependencies, "source_hashes": {file: files[file] for file in dependencies},
              "design_sha256": sha(design_path.read_bytes()), "actual_sha256": sha(actual_path.read_bytes()),
              "metrics": metrics}
    record_id = sha(canonical(record))
    folder = output / "comparisons" / record_id
    folder.mkdir(parents=True, exist_ok=True)
    for name, source in (("design.png", design_path), ("actual.png", actual_path)):
        (folder / name).write_bytes(source.read_bytes())
    make_pair(folder / "design.png", folder / "actual.png", folder / "pair.png")
    record["pair_sha256"] = sha((folder / "pair.png").read_bytes())
    write_json(folder / "record.json", record)
    return f"comparisons/{record_id}/record.json"


def read_comparison(data, output, reference, errors, *, current=False):
    cache_key = ("comparison", str(output), reference, current)
    if _READ_CACHE is not None and cache_key in _READ_CACHE:
        return _READ_CACHE[cache_key]
    before_errors = len(errors)
    path = _relative_file(output, reference, "comparison", errors)
    if path is None:
        return None
    record = read_json(path)
    if record.get("method") != METHOD or record.get("schema_version") != VERSION:
        errors.append("comparison: 必须由统一 compare 命令生成，方法/版本不匹配")
    sealed = {key: value for key, value in record.items() if key != "pair_sha256"}
    if path.parent.name != sha(canonical(sealed)) or path.parent.parent != output / "comparisons":
        errors.append("comparison: 对照记录被改写或来源目录错误")
    for name, field in (("design.png", "design_sha256"), ("actual.png", "actual_sha256"), ("pair.png", "pair_sha256")):
        image = _relative_file(path.parent, name, "comparison.image", errors)
        if image and sha(image.read_bytes()) != record.get(field):
            errors.append(f"comparison: {name} 内容与对照记录不一致")
    metrics = image_metrics(path.parent / "design.png", path.parent / "actual.png")
    if metrics != record.get("metrics"):
        errors.append("comparison: 像素结果与实际图片不一致")
    cond = record.get("condition", {})
    if cond != condition(data, cond.get("target_id"), cond.get("state_id")):
        errors.append("comparison: 设计版本、设备、视口、运行时、数据或状态变化，必须重新采集")
    files = load_snapshot(output, record.get("source_snapshot"), errors)
    if record.get("source_hashes") != {file: files.get(file) for file in record.get("source_files", [])}:
        errors.append("comparison: 运行证据与源码快照不一致")
    if current:
        dependencies = dependencies_for(data, cond.get("page_id"), record.get("node_id"))
        if record.get("source_files") != dependencies:
            errors.append("comparison: 源码依赖列表变化，必须重新采集")
        for file in dependencies:
            source = _relative_file(project_root(data, output), file, "current source", errors)
            if source and sha(source.read_bytes()) != record.get("source_hashes", {}).get(file):
                errors.append(f"comparison: 源码 {file} 已变化，受影响页面/组件实例必须重新采集")
    if _READ_CACHE is not None and len(errors) == before_errors:
        _READ_CACHE[cache_key] = record
    return record


def prepare(data):
    pages, targets, _ = index_scope(data)
    for phase in ("implementation", "final"):
        section = data.setdefault(phase, {})
        existing = {(item["target_id"], item["state_id"]): item for item in section.setdefault("reviews", [])}
        for tid, target in targets.items():
            for state in target["states"]:
                key = (tid, state["id"])
                review = existing.get(key)
                if review is None:
                    review = {"target_id": tid, "state_id": state["id"], "nodes": []}
                    section["reviews"].append(review)
                present = {item["node_id"] for item in review["nodes"]}
                for node_id in pages[target["page_id"]]["node_ids"]:
                    if node_id not in present:
                        review["nodes"].append({"node_id": node_id, "checks": {
                            check: {"result": "unverified", "reason": "尚未对照"}
                            for check in sorted(REVIEW_CHECKS)}})
    return data


def derive_node(item, record, errors, label):
    # Missing is always unverified; there is no default matched branch.
    checks = item.get("checks", {})
    if set(checks) - REVIEW_CHECKS:
        errors.append(f"{label}: 未知检查项")
    outcomes = {}
    for check in sorted(REVIEW_CHECKS):
        raw = checks.get(check, {})
        result = raw.get("result", "unverified")
        if result not in {"matched", "different", "unverified", "not_applicable"}:
            errors.append(f"{label}.{check}: 非法结论")
            result = "unverified"
        if result in {"different", "unverified", "not_applicable"} and not raw.get("reason"):
            errors.append(f"{label}.{check}: 需要明确差异/缺口/不适用原因")
        if result == "different" and raw.get("priority", "待评估") not in PRIORITIES:
            errors.append(f"{label}.{check}: 非法优先级")
        outcomes[check] = result
    if any(value in {"matched", "different"} for value in outcomes.values()):
        if record is None or item.get("method") != "visual+pixel":
            errors.append(f"{label}: 已核对结论需要设计、实际、并排证据及明确对照方法")
        if record and record["metrics"]["candidate"] and not item.get("pixel_explanation"):
            # Pixel differences are candidates, not a visual diagnosis.
            outcomes["pixel_candidate"] = "unverified"
    if all(value == "not_applicable" for value in outcomes.values()):
        errors.append(f"{label}: 可见节点不能把所有检查标为不适用")
    if outcomes.get("presence") == "not_applicable":
        errors.append(f"{label}: 范围内节点的存在性不能标为不适用")
    result = "different" if "different" in outcomes.values() else (
        "unverified" if "unverified" in outcomes.values() else "matched")
    return {"result": result, "complete": "unverified" not in outcomes.values(), "checks": outcomes}


def record_checks(data, output, phase, target_id, state_id, node_id, comparison, checks, explanation=""):
    record = read_comparison(data, output, comparison, errors := [], current=True)
    if record and (record["node_id"] != node_id or record["condition"] != condition(data, target_id, state_id)):
        errors.append("对照证据与目标/节点不一致")
    item = {"node_id": node_id, "comparison": comparison, "method": "visual+pixel",
            "checks": checks, "pixel_explanation": explanation}
    derive_node(item, record, errors, node_id)
    if errors:
        raise ValueError("; ".join(errors))
    prepare(data)
    review = next(item for item in data[phase]["reviews"]
                  if (item["target_id"], item["state_id"]) == (target_id, state_id))
    review["nodes"] = [item if old["node_id"] == node_id else old for old in review["nodes"]]
    for check, raw in checks.items():
        if raw.get("result") != "different":
            continue
        iid = issue_id(target_id, state_id, node_id, check)
        finding = {"id": iid, "target_id": target_id, "state_id": state_id, "node_id": node_id,
                   "check": check, "reason": raw["reason"], "priority": raw.get("priority", "待评估"),
                   "before_comparison": comparison}
        path = output / "findings" / iid / (Path(comparison).parent.name + ".json")
        if path.exists() and read_json(path) != finding:
            raise ValueError("已有差异证据不可覆盖；补充说明请写入 annotations")
        write_json(path, finding)
        original = path.parent / "000-original.json"
        if not original.exists():
            write_json(original, finding)
    return data


def _validate_scope(data, output, errors, *, allow_planned=False):
    pages, targets, nodes = index_scope(data)
    visible = {nid for nid, node in nodes.items() if node.get("visible") is True or node.get("visibility_status") == "unavailable"}
    assigned = []
    if not pages or len(pages) != len(data.get("pages", [])):
        errors.append("pages: 需要唯一页面 ID")
    for page in pages.values():
        if not page.get("name") or not page.get("node_ids"):
            errors.append("pages: 需要可读页面名称和节点范围")
        assigned.extend(page.get("node_ids", []))
        if "status" in page:
            errors.append("pages.status: 完成状态由子节点计算，不得手填")
    if len(assigned) != len(set(assigned)) or set(assigned) != visible:
        errors.append("pages.node_ids: 全部可见/可见性未知节点必须且只能分配一次")
    if not targets or len(targets) != len(data.get("targets", [])):
        errors.append("targets: 需要唯一目标 ID")
    for target in targets.values():
        if target.get("page_id") not in pages or not all(target.get(k) for k in ("platform", "viewport", "runtime", "data_id")):
            errors.append("targets: 需要页面、平台、视口、实际运行时和数据版本")
        if target.get("device") not in DEVICES:
            errors.append("targets.device: 必须声明真实设备类别")
        states = target.get("states", [])
        if not states or len({item["id"] for item in states}) != len(states):
            errors.append("targets.states: 需要唯一交互状态")
    if {target.get("page_id") for target in targets.values()} != set(pages):
        errors.append("每个页面必须至少声明一个运行目标")
    modules = data.get("modules", [])
    mids = {item["id"]: item for item in modules}
    if len(mids) != len(modules):
        errors.append("modules: 模块 ID 必须唯一")
    assigned = []
    for module in modules:
        pid = module.get("page_id")
        ids = module.get("design_node_ids", [])
        if pid not in pages or not set(ids).issubset(set(pages.get(pid, {}).get("node_ids", []))):
            errors.append("modules: 模块节点不属于声明页面")
        if not ids or not module.get("name") or not module.get("source_files"):
            errors.append("modules: 需要可读名称、节点和真实源码依赖")
        assigned.extend(ids)
        if "status" in module:
            errors.append("modules.status: 完成状态由子节点计算，不得手填")
    if len(assigned) != len(set(assigned)) or set(assigned) != visible:
        errors.append("modules: 每个范围节点必须且只能分配一次，不能遗漏实例内部")
    component_ids, instance_ids = set(), set()
    for component in data.get("components", []):
        cid = component.get("id")
        if not cid or cid in component_ids or not component.get("source_files") or not component.get("instances"):
            errors.append("components: 需要唯一组件 ID、源码依赖及全部页面实例")
        component_ids.add(cid)
        for instance in component.get("instances", []):
            if not instance.get("id") or instance["id"] in instance_ids:
                errors.append("components.instances: 实例 ID 必须唯一")
            instance_ids.add(instance.get("id"))
            module = mids.get(instance.get("module_id"), {})
            ids = instance.get("node_ids", [])
            if (not ids or module.get("page_id") != instance.get("page_id")
                    or not set(ids).issubset(module.get("design_node_ids", []))):
                errors.append("components.instances: 实例必须关联页面、模块及全部可见内部节点")
    for pid, page in pages.items():
        dependencies = set(page_sources(data, pid))
        for nid in page["node_ids"]:
            for ref in nodes.get(nid, {}).get("rendering", {}).get("code_refs", []):
                if ref.get("file") not in dependencies:
                    errors.append(f"节点 {nid} 源码未包含在页面/组件依赖中")
        planned = {ref["file"] for node in nodes.values() for ref in node.get("rendering", {}).get("code_refs", [])
                   if ref.get("planned") is True and isinstance(ref.get("file"), str)}
        root = project_root(data, output)
        for file in dependencies:
            if allow_planned and file in planned and not (root / file).exists():
                if Path(file).is_absolute() or not (root / file).resolve().is_relative_to(root):
                    errors.append("计划源码路径必须位于项目内")
            else:
                _relative_file(root, file, "模块/组件源码", errors)
    # A dependency used on several pages must fan out through a component record.
    for file in all_sources(data):
        consumers = {pid for pid in pages if file in page_sources(data, pid)}
        declared = {instance.get("page_id") for comp in data.get("components", [])
                    if file in comp.get("source_files", []) for instance in comp.get("instances", [])}
        if len(consumers) > 1 and not consumers.issubset(declared):
            errors.append(f"共享源码 {file} 缺少所有受影响页面的组件实例依赖")


def _reviews(data, output, phase, errors, *, current=True):
    pages, targets, _ = index_scope(data)
    expected = {(tid, state["id"]) for tid, target in targets.items() for state in target["states"]}
    result, seen = {}, set()
    for review in data.get(phase, {}).get("reviews", []):
        key = (review.get("target_id"), review.get("state_id"))
        if key not in expected or key in seen:
            errors.append(f"{phase}.reviews: 未声明或重复目标/状态 {key}")
            continue
        seen.add(key)
        if any(field in review for field in ("status", "review_complete", "node_verdicts")):
            errors.append(f"{phase}: 不接受自填完成状态或旧版结论，使用逐项 checks")
        expected_nodes = set(pages[targets[key[0]]["page_id"]]["node_ids"])
        node_map = {}
        for item in review.get("nodes", []):
            nid = item.get("node_id")
            if nid not in expected_nodes or nid in node_map:
                errors.append(f"{phase}: 重复或范围外节点 {nid}")
                continue
            record = read_comparison(data, output, item["comparison"], errors, current=current) if item.get("comparison") else None
            if record and (record["condition"] != condition(data, *key) or record["node_id"] != nid):
                errors.append(f"{phase}: 节点证据与目标/状态/节点不一致")
            decision = derive_node(item, record, errors, f"{phase}/{key}/{nid}")
            design_node = next(node for node in data["design"]["inventory"] if node["id"] == nid)
            if any(design_node.get(field) == "unavailable" for field in ("visibility_status", "design_status", "layout_status", "export_status")):
                decision.update(result="unverified", complete=False)
            node_map[nid] = {**decision, "raw": item, "record": record}
        for nid in expected_nodes - set(node_map):
            node_map[nid] = {"result": "unverified", "complete": False, "checks": {}, "raw": {}, "record": None}
        result[key] = {"nodes": node_map, "raw": review}
    for key in expected - seen:
        page = pages[targets[key[0]]["page_id"]]
        result[key] = {"nodes": {nid: {"result": "unverified", "complete": False, "checks": {}, "raw": {}, "record": None}
                                  for nid in page["node_ids"]}, "raw": {}}
    return result


def _findings(data, output, reviews, errors):
    findings, registered = {}, set()
    folder = output / "findings"
    for path in sorted(folder.rglob("*")) if folder.exists() else []:
        if not path.is_file():
            continue
        if path.suffix != ".json":
            errors.append(f"差异证据未登记：{path.relative_to(output)}；用 record 命令入账")
            continue
        finding = read_json(path)
        iid = issue_id(finding["target_id"], finding["state_id"], finding["node_id"], finding["check"])
        if iid != finding.get("id") or not finding.get("reason"):
            errors.append("findings: 稳定 ID 或差异原因错误")
        record = read_comparison(data, output, finding.get("before_comparison"), errors)
        if record and (record["node_id"] != finding["node_id"] or record["condition"] != condition(data, finding["target_id"], finding["state_id"])):
            errors.append("findings: 差异证据与页面/节点不对应")
        registered.add((iid, finding.get("before_comparison")))
        findings.setdefault(iid, finding)
    for key, review in reviews.items():
        for nid, node in review["nodes"].items():
            for check, result in node["checks"].items():
                if result == "different":
                    iid = issue_id(*key, nid, check)
                    if (iid, node["raw"].get("comparison")) not in registered:
                        errors.append(f"{iid}: different 结论未通过统一 record 命令登记差异证据")
    return findings


def _repair(data, output, finding, repair, final_nodes, errors, audit):
    reasons = []
    key = (finding["target_id"], finding["state_id"])
    node = final_nodes[key]["nodes"].get(finding["node_id"], {})
    if node.get("result") != "matched" or not node.get("complete"):
        reasons.append("最终逐项视觉对照尚未全部吻合")
    before = read_comparison(data, output, repair["before_comparison"], errors) if repair.get("before_comparison") else None
    baseline = read_comparison(data, output, repair["baseline_comparison"], errors) if repair.get("baseline_comparison") else None
    after = node.get("record")
    if repair.get("before_comparison") != finding["before_comparison"]:
        reasons.append("修复前证据必须来自最初登记的差异")
    if before and baseline and after:
        if not (before["condition"] == baseline["condition"] == after["condition"]
                and before["node_id"] == baseline["node_id"] == after["node_id"]
                and before["design_sha256"] == baseline["design_sha256"] == after["design_sha256"]):
            reasons.append("设计、设备、视口、数据或状态不一致，不能关闭问题")
        changed = {file for file in set(before["source_hashes"]) | set(after["source_hashes"])
                   if before["source_hashes"].get(file) != after["source_hashes"].get(file)}
        audit["source_changes"] = [{"file": file, "before_sha256": before["source_hashes"].get(file),
                                     "after_sha256": after["source_hashes"].get(file)} for file in sorted(changed)]
        if not changed:
            reasons.append("没有实际产品源码变更，不能算修复")
        affected = {instance["id"]: instance for component in data.get("components", [])
                    if changed.intersection(component.get("source_files", [])) for instance in component["instances"]}
        audit["affected_instances"] = sorted(affected)
        for instance in affected.values():
            affected_keys = [(target["id"], state["id"]) for target in data["targets"]
                             if target["page_id"] == instance["page_id"] for state in target["states"]]
            for affected_key in affected_keys:
                review = final_nodes[affected_key]
                if any(review["nodes"][nid]["result"] != "matched" or not review["nodes"][nid]["complete"]
                       for nid in instance["node_ids"]):
                    reasons.append(f"公共组件实例 {instance['id']} / {affected_key} 尚未逐项吻合")
                if not review["raw"].get("page_comparison"):
                    reasons.append(f"公共组件实例 {instance['id']} 缺少最终全页复验")
        if after["metrics"]["mae"] > baseline["metrics"]["mae"] + 1e-9:
            reasons.append("局部像素误差比原始基线更差，阻止计为已修复")
        if after["metrics"]["mae"] > before["metrics"]["mae"] + 1e-9:
            reasons.append("局部像素误差比修复前更差")
    else:
        reasons.append("缺少修复前、原始基线或最终运行对照")
    target = next(target for target in data["targets"] if target["id"] == key[0])
    initial_page = target.get("baseline_page_comparison")
    final_page = final_nodes[key]["raw"].get("page_comparison")
    # Per-state baselines avoid treating one initial-state image as all states.
    initial_page = target.get("baseline_pages", {}).get(key[1], initial_page)
    if not initial_page or not final_page:
        reasons.append("缺少该页面状态的全页原始基线与最终回归证据")
    else:
        original = read_comparison(data, output, initial_page, errors)
        current = read_comparison(data, output, final_page, errors, current=True)
        if original and current:
            if (original["node_id"] != "@page" or current["node_id"] != "@page"
                    or original["condition"] != current["condition"] or current["condition"] != condition(data, *key)
                    or original["design_sha256"] != current["design_sha256"]):
                reasons.append("全页回归条件或设计不一致")
            elif current["metrics"]["mae"] > original["metrics"]["mae"] + 1e-9:
                reasons.append("整页比原始基线更差，阻止计为已修复")
            if baseline and baseline["source_snapshot"] != original["source_snapshot"]:
                reasons.append("局部原始基线必须与该页面最初绑定的全页基线来自同一源码快照")
    return reasons


def assess(data, output, stage="final"):
    global _READ_CACHE
    _READ_CACHE = {}
    try:
        return _assess(data, output, stage)
    finally:
        _READ_CACHE = None


def _assess(data, output, stage):
    output = output.resolve()
    errors = validate_design(data, output)
    result = {"schema_version": VERSION, "stage": stage, "errors": errors,
              "counts": {"matched": 0, "different": 0, "unverified": 0},
              "pages": [], "modules": [], "components": [], "issues": [], "repairs": [],
              "coverage": [], "page_coverage": [], "process_coverage": [], "node_results": []}
    if errors:
        return result
    _validate_scope(data, output, errors, allow_planned=stage == "design")
    if errors or stage == "design":
        return result
    for section in (data.get("implementation", {}), data.get("final", {})):
        if any(field in section for field in ("status", "review_complete", "retested_after_last_change", "skill_repairs")):
            errors.append("完成状态/修复状态必须由工具计算，不能手填")
    # Prior module evidence stays historical after a repair; only the selected
    # phase must match the current source. Findings preserve prior differences.
    selected = _reviews(data, output, stage, errors)
    if stage == "final":
        implementation = _reviews(data, output, "implementation", errors, current=False)
        _findings(data, output, implementation, errors)
        for key, review in implementation.items():
            for nid, node in review["nodes"].items():
                if not node["complete"]:
                    result["process_coverage"].append({"target_id": key[0], "state_id": key[1], "node_id": nid,
                                                       "reason": "实现阶段逐项对照尚未完成，不能跳过该阶段"})
    findings = _findings(data, output, selected, errors)
    for iid, annotation in data.get("annotations", {}).items():
        if (iid not in findings or not isinstance(annotation, dict)
                or set(annotation) - {"priority", "note"}
                or annotation.get("priority", "待评估") not in PRIORITIES
                or not isinstance(annotation.get("note", ""), str)):
            errors.append("annotations: 仅允许已登记问题的有效priority和文本note，不能覆盖计算状态")
    if errors:
        return result
    pages, targets, nodes = index_scope(data)
    if stage == "final":
        unread = [name for name, state in data["design"]["instructions"].items() if state == "unavailable"]
        if unread:
            for key in selected:
                result["process_coverage"].append({"target_id": key[0], "state_id": key[1], "node_id": "@design",
                                                   "reason": "设计说明未读取：" + ", ".join(unread) + "；不能推断为空"})
        for key, review in selected.items():
            reference = review["raw"].get("page_comparison")
            if not reference:
                result["page_coverage"].append({"target_id": key[0], "state_id": key[1], "node_id": "@page",
                                                "reason": "最终全页连续性/接缝运行证据未采集"})
                continue
            page_record = read_comparison(data, output, reference, errors, current=True)
            if page_record and (page_record["node_id"] != "@page" or page_record["condition"] != condition(data, *key)):
                errors.append("全页最终对照与目标/状态不一致")
            if page_record and page_record["metrics"]["candidate"] and not review["raw"].get("page_pixel_explanation"):
                result["page_coverage"].append({"target_id": key[0], "state_id": key[1], "node_id": "@page",
                                                "reason": "全页像素候选尚未逐项解释；不能凭局部结论通过"})
            baseline_ref = targets[key[0]].get("baseline_pages", {}).get(key[1])
            if baseline_ref and page_record:
                baseline = read_comparison(data, output, baseline_ref, errors)
                if baseline and (baseline["condition"] != page_record["condition"]
                                 or baseline["design_sha256"] != page_record["design_sha256"]):
                    errors.append("原始全页基线与最终对照的设计/运行条件不一致")
                elif baseline and page_record["metrics"]["mae"] > baseline["metrics"]["mae"] + 1e-9:
                    result["page_coverage"].append({"target_id": key[0], "state_id": key[1], "node_id": "@page",
                                                    "reason": "全页比原始基线恶化，不能完成验收"})
        gaps = {}
        for gap in result["page_coverage"]:
            key = (gap["target_id"], gap["state_id"])
            if key in gaps:
                gaps[key]["reason"] += "；" + gap["reason"]
            else:
                gaps[key] = gap
        result["page_coverage"] = list(gaps.values())
    for key, review in selected.items():
        for nid, node in review["nodes"].items():
            result["counts"][node["result"]] += 1
            result["node_results"].append({"target_id": key[0], "state_id": key[1], "node_id": nid,
                                            "result": node["result"], "complete": node["complete"],
                                            "checks": node["checks"], "comparison": node["raw"].get("comparison")})
            if not node["complete"]:
                result["coverage"].append({"target_id": key[0], "state_id": key[1], "node_id": nid,
                                           "reason": node["raw"].get("pixel_explanation") or "逐项对照/像素候选/依据未完成"})
    def status(entries):
        if not entries or any(not item["complete"] for item in entries):
            return "unverified"
        return "different" if any(item["result"] == "different" for item in entries) else "matched"
    for pid, page in pages.items():
        entries = [node for key, review in selected.items() if targets[key[0]]["page_id"] == pid for node in review["nodes"].values()]
        page_status = status(entries)
        if any(targets[gap["target_id"]]["page_id"] == pid for gap in result["page_coverage"]):
            page_status = "unverified"
        if any(targets[gap["target_id"]]["page_id"] == pid for gap in result["process_coverage"]):
            page_status = "unverified"
        result["pages"].append({"id": pid, "name": page["name"], "status": page_status})
    for module in data["modules"]:
        entries = [node for key, review in selected.items() if targets[key[0]]["page_id"] == module["page_id"]
                   for nid, node in review["nodes"].items() if nid in module["design_node_ids"]]
        result["modules"].append({"id": module["id"], "status": status(entries)})
    for component in data.get("components", []):
        instances = []
        for instance in component["instances"]:
            entries = [node for key, review in selected.items() if targets[key[0]]["page_id"] == instance["page_id"]
                       for nid, node in review["nodes"].items() if nid in instance["node_ids"]]
            instances.append({"id": instance["id"], "page_id": instance["page_id"], "status": status(entries)})
        statuses = {item["status"] for item in instances}
        component_status = "unverified" if "unverified" in statuses else ("different" if "different" in statuses else "matched")
        result["components"].append({"id": component["id"], "instances": instances, "status": component_status})
    repair_map = {}
    for repair in data.get("repairs", []):
        iid = repair.get("issue_id")
        if iid not in findings or iid in repair_map:
            errors.append("repairs: 未登记或重复问题 ID")
        if "status" in repair or "result" in repair:
            errors.append("repairs: 不接受自填 repaired/resolved 状态")
        repair_map[iid] = repair
    for iid, finding in findings.items():
        key = (finding["target_id"], finding["state_id"])
        node = selected[key]["nodes"].get(finding["node_id"], {})
        reasons = ["尚未完成有源码变更及基线对照的修复复验"]
        audit = {}
        if stage == "final" and iid in repair_map:
            reasons = _repair(data, output, finding, repair_map[iid], selected, errors, audit)
            changed_files = {item["file"] for item in audit.get("source_changes", [])}
            affected_pages = {targets[key[0]]["page_id"]}
            affected_pages.update(instance["page_id"] for component in data.get("components", [])
                                  if changed_files.intersection(component.get("source_files", []))
                                  for instance in component["instances"])
            if any(targets[gap["target_id"]]["page_id"] in affected_pages
                   for gap in result["page_coverage"] + result["coverage"] + result["process_coverage"]):
                reasons.append("本页或公共组件受影响页面仍有未完成的节点/全页/阶段复验")
        pair_ref = node.get("raw", {}).get("comparison") or finding["before_comparison"]
        location = pages[targets[key[0]]["page_id"]]["name"] + " / " + nodes[finding["node_id"]]["name"]
        item = {**finding, "location": location, "device": targets[key[0]]["device"],
                "screenshot": str(Path(pair_ref).parent / "pair.png"), "reasons": reasons, **audit}
        if not reasons:
            item["after_comparison"] = pair_ref
            result["repairs"].append(item)
        else:
            current_diff = node.get("checks", {}).get(finding["check"]) == "different"
            item["status"] = "待修复" if current_diff else "待确认"
            item["reason"] = node.get("raw", {}).get("checks", {}).get(finding["check"], {}).get("reason") or finding["reason"]
            result["issues"].append(item)
    for issue in result["issues"]:
        pid = targets[issue["target_id"]]["page_id"]
        for page in result["pages"]:
            if page["id"] == pid and page["status"] == "matched":
                page["status"] = "pending"
        affected_modules = {module["id"] for module in data["modules"] if issue["node_id"] in module["design_node_ids"]}
        for module in result["modules"]:
            if module["id"] in affected_modules and module["status"] == "matched":
                module["status"] = "pending"
        for component, raw in zip(result["components"], data.get("components", [])):
            for instance, source in zip(component["instances"], raw["instances"]):
                if issue["node_id"] in source["node_ids"] and instance["status"] == "matched":
                    instance["status"] = "pending"
                    if component["status"] == "matched":
                        component["status"] = "pending"
    result["complete"] = not errors and not result["issues"] and not result["coverage"] and not result["page_coverage"] and not result["process_coverage"]
    return result


def tool_digest():
    root = Path(__file__).parent
    return sha(b"".join((root / file).read_bytes() for file in ("workflow.py", "design_contract.py", "run_ui.py", "check_run.py")))


def validate_reports(data, output, assessment):
    errors = []
    manifest = output / "reports" / "manifest.json"
    if not manifest.is_file():
        return ["缺少统一 report 命令生成的报告清单；项目临时脚本不能作为最终出表入口"]
    report = read_json(manifest)
    if (report.get("tool_sha256") != tool_digest() or report.get("assessment_sha256") != sha(canonical(assessment))
            or report.get("input_sha256") != sha(canonical(data))):
        errors.append("报告工具版本或逐项结论已变化，必须用统一 report 命令重新生成")
    tables = (("issues.xlsx", "验收记录", ["设备", "截图", "问题描述", "优先级", "验收状态", "备注"], assessment["issues"], 3),
              ("已修复问题记录.xlsx", "已修复问题记录", ["位置", "修复前", "修复后", "问题描述", "修复状态", "备注"], assessment["repairs"], 4))
    for name, title, headers, items, description_col in tables:
        path = output / "reports" / name
        if not path.is_file() or sha(path.read_bytes()) != report.get("files", {}).get(name):
            errors.append(f"{name}: 未通过统一生成器生成或生成后被改写")
            continue
        if _xlsx_sheet_names(path, name, errors) != [title]:
            errors.append(f"{name}: 工作表不符合单主表要求")
        rows, anchors, payloads = _xlsx_repair_table(path, name, errors, sheet_title=title)
        if [rows.get(1, {}).get(col) for col in range(1, 7)] != headers:
            errors.append(f"{name}: 六列表头不正确")
        for row, item in enumerate(items, 2):
            if not str(rows.get(row, {}).get(description_col, "")).startswith(f"[{item['id']}]"):
                errors.append(f"{name}: 问题行与台账不一致")
            images = {2: item["screenshot"]} if name == "issues.xlsx" else {
                2: str(Path(item["before_comparison"]).parent / "actual.png"), 3: item["screenshot"]}
            for column, reference in images.items():
                if (row, column) not in anchors or payloads.get((row, column)) != (output / reference).read_bytes():
                    errors.append(f"{name}: 缺少对应局部嵌图或图片内容不一致")
    return errors
