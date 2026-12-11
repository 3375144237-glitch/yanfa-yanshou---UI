#!/usr/bin/env python3
"""Validate an evidence-backed UI implementation run (schema version 2)."""

import argparse
import hashlib
import json
import posixpath
import re
from pathlib import Path
from zipfile import BadZipFile, ZipFile
from urllib.parse import unquote


INSTRUCTION_STATES = {"read", "empty", "unavailable", "not_applicable"}
NODE_STATES = {"read", "unavailable", "not_applicable"}
RENDER_MODES = {"code", "asset", "covered", "platform", "unresolved", "not_rendered"}
REVIEW_CHECKS = {"presence", "content", "geometry", "layout", "layering", "assets", "text", "interaction", "continuity"}
NODE_VERDICTS = {"matched", "different", "unverified"}


def _relative_file(root, value, label, errors):
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{label}: 路径未填写")
        return None
    path = Path(value)
    if path.is_absolute():
        errors.append(f"{label}: 请使用相对路径")
        return None
    resolved = (root / path).resolve()
    if not resolved.is_relative_to(root.resolve()):
        errors.append(f"{label}: 路径不能指向指定根目录之外")
        return None
    if not resolved.is_file():
        errors.append(f"{label}: 文件不存在：{value}")
        return None
    return resolved


def _source_digest(root, files, errors):
    digest = hashlib.sha256()
    if not isinstance(files, list) or not files or not all(isinstance(value, str) for value in files):
        errors.append("final.source_files: 必须填写唯一的源码相对路径列表")
        return ""
    if len(set(files)) != len(files):
        errors.append("final.source_files: 路径必须唯一")
    found = 0
    for value in sorted(set(files)):
        path = _relative_file(root, value, f"源码 {value}", errors)
        if path is None:
            continue
        digest.update(path.relative_to(root.resolve()).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        found += 1
    return digest.hexdigest() if found == len(set(files)) else ""


def _xlsx_text(path, label, errors):
    if path is None:
        return ""
    try:
        with ZipFile(path) as archive:
            names = [name for name in archive.namelist()
                     if name == "xl/sharedStrings.xml" or name.startswith("xl/worksheets/sheet") and name.endswith(".xml")]
            if not any(name.startswith("xl/worksheets/sheet") for name in names):
                errors.append(f"{label}: XLSX 中没有工作表")
                return ""
            return _decode_xlsx_strings(archive, names)
    except (OSError, BadZipFile) as exc:
        errors.append(f"{label}: 不是可读取的 XLSX：{exc}")
        return ""


def _xlsx_repair_table(path, label, errors, sheet_title="已修复问题记录"):
    """Read a workbook table and picture anchors without third-party modules."""
    import xml.etree.ElementTree as ET

    if path is None:
        return {}, set(), {}
    main_ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    doc_rel_ns = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    package_rel_ns = "http://schemas.openxmlformats.org/package/2006/relationships"
    drawing_ns = "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"
    ns = {"s": main_ns, "r": doc_rel_ns, "p": package_rel_ns, "xdr": drawing_ns}
    try:
        with ZipFile(path) as archive:
            names = set(archive.namelist())
            workbook_root = ET.fromstring(archive.read("xl/workbook.xml"))
            workbook_rels = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
            rel_targets = {item.get("Id"): item.get("Target")
                           for item in workbook_rels.findall("p:Relationship", ns)}
            target = None
            for sheet in workbook_root.findall("s:sheets/s:sheet", ns):
                if sheet.get("name") == sheet_title:
                    target = rel_targets.get(sheet.get(f"{{{doc_rel_ns}}}id"))
                    break
            if not target:
                errors.append(f"{label}: 缺少“{sheet_title}”工作表")
                return {}, set(), {}
            sheet_part = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join("xl", target))
            if sheet_part not in names:
                errors.append(f"{label}: 找不到“{sheet_title}”主表 XML")
                return {}, set(), {}
            strings = []
            if "xl/sharedStrings.xml" in names:
                shared_root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
                strings = ["".join(item.itertext()) for item in shared_root.findall("s:si", ns)]
            sheet_root = ET.fromstring(archive.read(sheet_part))
            rows = {}
            for row_node in sheet_root.findall(".//s:sheetData/s:row", ns):
                row_index = int(row_node.get("r", "0"))
                cells = {}
                for cell in row_node.findall("s:c", ns):
                    match = re.match(r"([A-Z]+)", cell.get("r", ""))
                    if not match:
                        continue
                    column = 0
                    for char in match.group(1):
                        column = column * 26 + ord(char) - ord("A") + 1
                    value = cell.find("s:v", ns)
                    inline = cell.find("s:is", ns)
                    if cell.get("t") == "s" and value is not None:
                        try:
                            cell_value = strings[int(value.text)]
                        except (ValueError, IndexError):
                            cell_value = ""
                    elif inline is not None:
                        cell_value = "".join(inline.itertext())
                    else:
                        cell_value = value.text or "" if value is not None else ""
                    cells[column] = cell_value
                rows[row_index] = cells

            image_anchors = set()
            image_payloads = {}
            drawing = sheet_root.find("s:drawing", ns)
            if drawing is not None:
                sheet_rels_part = posixpath.join(posixpath.dirname(sheet_part), "_rels",
                                                 posixpath.basename(sheet_part) + ".rels")
                if sheet_rels_part in names:
                    sheet_rels = ET.fromstring(archive.read(sheet_rels_part))
                    drawing_target = next((item.get("Target") for item in sheet_rels.findall("p:Relationship", ns)
                                           if item.get("Id") == drawing.get(f"{{{doc_rel_ns}}}id")), None)
                    if drawing_target:
                        drawing_part = (drawing_target.lstrip("/") if drawing_target.startswith("/") else
                                        posixpath.normpath(posixpath.join(posixpath.dirname(sheet_part), drawing_target)))
                        if drawing_part in names:
                            drawing_root = ET.fromstring(archive.read(drawing_part))
                            drawing_rels_part = posixpath.join(posixpath.dirname(drawing_part), "_rels",
                                                               posixpath.basename(drawing_part) + ".rels")
                            drawing_rel_targets = {}
                            if drawing_rels_part in names:
                                drawing_rels = ET.fromstring(archive.read(drawing_rels_part))
                                drawing_rel_targets = {item.get("Id"): item.get("Target")
                                                       for item in drawing_rels.findall("p:Relationship", ns)}
                            for anchor in list(drawing_root.findall("xdr:oneCellAnchor", ns)) + list(drawing_root.findall("xdr:twoCellAnchor", ns)):
                                origin = anchor.find("xdr:from", ns)
                                picture = anchor.find("xdr:pic", ns)
                                if origin is None or picture is None:
                                    continue
                                row_node = origin.find("xdr:row", ns)
                                col_node = origin.find("xdr:col", ns)
                                if row_node is not None and col_node is not None:
                                    anchor_key = (int(row_node.text) + 1, int(col_node.text) + 1)
                                    image_anchors.add(anchor_key)
                                    blip = picture.find("xdr:blipFill/a:blip", {
                                        "xdr": drawing_ns,
                                        "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
                                        "r": doc_rel_ns,
                                    })
                                    if blip is not None:
                                        rel_id = blip.get(f"{{{doc_rel_ns}}}embed")
                                        media_target = drawing_rel_targets.get(rel_id)
                                        if media_target:
                                            media_part = (media_target.lstrip("/") if media_target.startswith("/") else
                                                          posixpath.normpath(posixpath.join(posixpath.dirname(drawing_part), media_target)))
                                            if media_part in names:
                                                image_payloads[anchor_key] = archive.read(media_part)
            return rows, image_anchors, image_payloads
    except (OSError, BadZipFile, KeyError, ValueError, ET.ParseError) as exc:
        errors.append(f"{label}: 无法读取工作表和图片：{exc}")
        return {}, set(), {}


def _xlsx_sheet_names(path, label, errors):
    import xml.etree.ElementTree as ET

    if path is None:
        return []
    try:
        with ZipFile(path) as archive:
            root = ET.fromstring(archive.read("xl/workbook.xml"))
            ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
            return [sheet.get("name", "") for sheet in root.findall("s:sheets/s:sheet", ns)]
    except (OSError, BadZipFile, KeyError, ET.ParseError) as exc:
        errors.append(f"{label}: 无法读取工作表列表：{exc}")
        return []


def _valid_image(path):
    """Reject text placeholders and empty files where screenshot evidence is required."""
    if path is None:
        return False
    try:
        data = path.read_bytes()
    except OSError:
        return False
    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24 and data[12:16] == b"IHDR":
        width = int.from_bytes(data[16:20], "big")
        height = int.from_bytes(data[20:24], "big")
        return width > 0 and height > 0
    return len(data) >= 4 and data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9")
def _decode_xlsx_strings(archive, names):
    import xml.etree.ElementTree as ET

    ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    shared = []
    if "xl/sharedStrings.xml" in names:
        root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
        shared = ["".join(node.itertext()) for node in root.findall("s:si", ns)]
    values = []
    for name in names:
        if not name.startswith("xl/worksheets/sheet"):
            continue
        root = ET.fromstring(archive.read(name))
        for cell in root.findall(".//s:c", ns):
            value = cell.find("s:v", ns)
            inline = cell.find("s:is", ns)
            if cell.get("t") == "s" and value is not None:
                try:
                    values.append(shared[int(value.text)])
                except (ValueError, IndexError):
                    continue
            elif inline is not None:
                values.append("".join(inline.itertext()))
            elif value is not None:
                values.append(value.text or "")
    return "\n".join(values)


def source_digest(root, files, errors):
    """Public helper used by the CLI and tests."""
    return _source_digest(root, files, errors)


def _read_export_manifest(output_root, design, errors):
    path = _relative_file(output_root, design.get("export_manifest"), "design.export_manifest", errors)
    if path is None:
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        errors.append(f"design.export_manifest: 无法读取 JSON：{exc}")
        return {}
    exports = data.get("exports") if isinstance(data, dict) else None
    if not isinstance(exports, list):
        errors.append("design.export_manifest: exports 必须是列表；无切图时使用空列表")
        return {}
    result = {}
    for index, item in enumerate(exports):
        if (not isinstance(item, dict) or not item.get("node_id")
                or item.get("property") != "exportSettings"
                or not isinstance(item.get("settings"), list) or not item["settings"]
                or not isinstance(item.get("formats"), list) or not item["formats"]
                or not item.get("source_url") or not item.get("evidence")):
            errors.append(f"design.export_manifest.exports[{index}]: 需要 node_id、source_url、evidence、property=exportSettings、settings 和 formats")
            continue
        source_url = unquote(item["source_url"])
        if item["node_id"].replace(":", "-") not in source_url.replace(":", "-"):
            errors.append(f"design.export_manifest.exports[{index}].source_url: 链接必须指向该导出节点")
        evidence_path = _relative_file(output_root, item["evidence"], f"design.export_manifest.exports[{index}].evidence", errors)
        if evidence_path is not None:
            try:
                evidence_data = json.loads(evidence_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                errors.append(f"design.export_manifest.exports[{index}].evidence: 必须是保存的 Figma 节点 JSON：{exc}")
            else:
                source_settings = _find_node_export_settings(evidence_data, item["node_id"])
                if source_settings != item["settings"]:
                    errors.append(f"design.export_manifest.exports[{index}].evidence: Figma 节点读取结果未找到相同的 exportSettings")
        node_id = item["node_id"]
        if node_id in result:
            errors.append(f"design.export_manifest: 重复导出节点 {node_id}")
        result[node_id] = item
    return result


def _find_node_export_settings(value, node_id):
    if isinstance(value, dict):
        if value.get("id") == node_id and "exportSettings" in value:
            return value["exportSettings"]
        for child in value.values():
            found = _find_node_export_settings(child, node_id)
            if found is not None:
                return found
    elif isinstance(value, list):
        for child in value:
            found = _find_node_export_settings(child, node_id)
            if found is not None:
                return found
    return None


def _validate_instructions(design, errors):
    instructions = design.get("instructions")
    notes = design.get("instruction_notes")
    if not isinstance(instructions, dict) or not isinstance(notes, dict):
        errors.append("design.instructions/instruction_notes: 必须分别记录 Comment、Annotation、Measurement")
        return
    for name in ("comments", "annotations", "measurements"):
        if instructions.get(name) not in INSTRUCTION_STATES:
            errors.append(f"design.instructions.{name}: 标记 read、empty、unavailable 或 not_applicable")
        if instructions.get(name) == "unavailable" and not notes.get(name):
            errors.append(f"design.instruction_notes.{name}: 无法读取时写原因和受影响范围")


def _read_node_snapshot(output_root, design, errors):
    path = _relative_file(output_root, design.get("node_snapshot"), "design.node_snapshot", errors)
    if path is None:
        return {}
    try:
        snapshot = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        errors.append(f"design.node_snapshot: 无法读取 JSON：{exc}")
        return {}
    if not isinstance(snapshot, dict):
        errors.append("design.node_snapshot: 必须是 Figma 节点清单对象")
        return {}
    if snapshot.get("figma_url") != design.get("figma_url") or snapshot.get("page") != design.get("page"):
        errors.append("design.node_snapshot: 设计链接和页面必须与清单一致")
    nodes = snapshot.get("nodes")
    if not isinstance(nodes, list) or len(nodes) != snapshot.get("node_count") or len(nodes) != design.get("node_count"):
        errors.append("design.node_snapshot: 原始核对节点数、node_count、inventory 必须一致")
        return {}
    result = {}
    for index, node in enumerate(nodes):
        if not isinstance(node, dict) or not isinstance(node.get("id"), str) or not node["id"]:
            errors.append(f"design.node_snapshot.nodes[{index}]: 缺少节点 ID")
            continue
        if node["id"] in result:
            errors.append(f"design.node_snapshot.nodes[{index}]: 重复节点 ID {node['id']}")
        result[node["id"]] = node
        for field in ("parent_id", "name", "kind", "visibility_status", "visible", "bbox", "design_status", "layout", "layout_status", "export_settings", "export_status"):
            if field not in node:
                errors.append(f"design.node_snapshot.nodes[{index}]: 缺少 {field}")
    if len(result) != design.get("node_count"):
        errors.append("design.node_snapshot: 节点 ID 必须唯一且数量匹配")
    return result


def _node_scope(inventory):
    return {node["id"] for node in inventory
            if isinstance(node, dict) and isinstance(node.get("id"), str)
            and (node.get("visible") is True or node.get("visibility_status") == "unavailable")}


def _validate_rendering(node, node_by_id, exports, project_root, output_root, index, errors):
    label = f"design.inventory[{index}]"
    rendering = node.get("rendering")
    if not isinstance(rendering, dict) or rendering.get("mode") not in RENDER_MODES:
        errors.append(f"{label}.rendering: 必须记录 code、asset、covered、platform、unresolved 或 not_rendered")
        return
    mode = rendering["mode"]
    if node.get("visible") is False:
        if mode != "not_rendered" or not rendering.get("reason"):
            errors.append(f"{label}.rendering: 隐藏节点须标 not_rendered 并说明原因")
        return
    if mode in {"code", "platform"}:
        refs = rendering.get("code_refs")
        if not isinstance(refs, list) or not refs:
            errors.append(f"{label}.rendering.code_refs: 代码实现需记录源码文件和组件/选择器")
        else:
            for ref_index, ref in enumerate(refs):
                if not isinstance(ref, dict) or not ref.get("locator"):
                    errors.append(f"{label}.rendering.code_refs[{ref_index}]: 需要 locator")
                    continue
                _relative_file(project_root, ref.get("file"), f"{label} 源码映射", errors)
    elif mode == "asset":
        export_id = rendering.get("export_node_id")
        if export_id != node.get("id"):
            errors.append(f"{label}.rendering: 图片必须对应本节点明确标记的导出节点 ID")
        settings = node.get("export_settings")
        if node.get("export_status") != "read" or not isinstance(settings, list) or not settings:
            errors.append(f"{label}.export_settings: 图片使用要求本节点已读取到非空 Figma 导出设置")
        entry = exports.get(export_id)
        if entry is None:
            errors.append(f"{label}.rendering: Figma 导出清单中没有节点 {export_id}；未标记导出属性不能贴图")
        else:
            if entry.get("settings") != settings:
                errors.append(f"{label}.rendering: 导出清单设置与本节点读取到的 Figma export_settings 不一致")
            if not isinstance(rendering.get("format"), str) or rendering["format"] not in entry.get("formats", []):
                errors.append(f"{label}.rendering.format: 必须匹配该节点的 Figma 导出格式")
            setting_formats = set()
            for item in settings or []:
                setting_format = item.get("format") if isinstance(item, dict) else item
                if isinstance(setting_format, str):
                    setting_formats.add(setting_format)
            if rendering.get("format") not in setting_formats:
                errors.append(f"{label}.rendering.format: 必须出现在本节点读取到的 export_settings 中")
            image_file = rendering.get("file")
            if entry.get("file") != image_file:
                errors.append(f"{label}.rendering.file: 必须与 Figma 导出清单的节点资源一致")
            _relative_file(project_root, image_file, f"{label} 导出素材", errors)
    elif mode == "covered":
        ancestor_id = rendering.get("covered_by_node_id")
        ancestor = node_by_id.get(ancestor_id)
        if not ancestor or ancestor.get("rendering", {}).get("mode") != "asset" or not rendering.get("reason"):
            errors.append(f"{label}.rendering: covered 只能引用有导出标记的祖先素材节点，并说明无法单独实现的原因")
        elif node.get("kind", "").upper() == "TEXT":
            errors.append(f"{label}.rendering: 可编辑文字必须用代码，不能藏在祖先切图里")
        else:
            current = node.get("parent_id")
            ancestors = set()
            while current in node_by_id and current not in ancestors:
                ancestors.add(current)
                current = node_by_id[current].get("parent_id")
            if ancestor_id not in ancestors:
                errors.append(f"{label}.rendering.covered_by_node_id: 被引用节点不是本节点祖先")
    elif mode == "unresolved" and not rendering.get("reason"):
        errors.append(f"{label}.rendering.reason: 未解决节点说明缺口")


def _validate_review(review, label, expected_nodes, output_root, errors):
    if not isinstance(review, dict):
        errors.append(f"{label}: 格式错误")
        return
    status = review.get("status")
    reviewed = review.get("reviewed_node_ids")
    unverified = review.get("unverified_node_ids")
    if not isinstance(reviewed, list) or not isinstance(unverified, list):
        errors.append(f"{label}: 必须列 reviewed_node_ids 和 unverified_node_ids")
        reviewed, unverified = [], []
    if len(set(reviewed)) != len(reviewed) or len(set(unverified)) != len(unverified):
        errors.append(f"{label}: 节点 ID 不得重复")
    if set(reviewed) & set(unverified):
        errors.append(f"{label}: 同一节点不能同时标为已核对和未验收")
    if set(reviewed) | set(unverified) != expected_nodes:
        missing = expected_nodes - set(reviewed) - set(unverified)
        extra = (set(reviewed) | set(unverified)) - expected_nodes
        errors.append(f"{label}: 必须覆盖该模块全部范围节点；缺少={sorted(missing)}，范围外={sorted(extra)}")
    verdicts = review.get("node_verdicts")
    verdict_ids = []
    verdict_reviewed = set()
    verdict_unverified = set()
    if not isinstance(verdicts, list):
        errors.append(f"{label}.node_verdicts: 每个节点必须明确标记 matched、different 或 unverified")
        verdicts = []
    for verdict_index, verdict in enumerate(verdicts):
        verdict_label = f"{label}.node_verdicts[{verdict_index}]"
        if not isinstance(verdict, dict) or not verdict.get("node_id"):
            errors.append(f"{verdict_label}: 需要 node_id、result 和 issue_ids")
            continue
        node_id = verdict["node_id"]
        result = verdict.get("result")
        issue_ids = verdict.get("issue_ids")
        verdict_ids.append(node_id)
        if result not in NODE_VERDICTS:
            errors.append(f"{verdict_label}.result: 只能是 matched、different 或 unverified")
        elif result == "unverified":
            verdict_unverified.add(node_id)
        else:
            verdict_reviewed.add(node_id)
        if not isinstance(issue_ids, list) or any(not isinstance(issue_id, str) or not issue_id for issue_id in issue_ids):
            errors.append(f"{verdict_label}.issue_ids: 必须是问题 ID 列表；无关联时用空列表")
            issue_ids = []
        if len(issue_ids) != len(set(issue_ids)):
            errors.append(f"{verdict_label}.issue_ids: 问题 ID 不得重复")
        if result == "matched" and issue_ids:
            errors.append(f"{verdict_label}: matched 节点不能关联差异问题 ID")
        if result == "different" and not issue_ids:
            errors.append(f"{verdict_label}: different 节点必须关联至少一个问题 ID")
    if len(verdict_ids) != len(set(verdict_ids)) or set(verdict_ids) != expected_nodes:
        errors.append(f"{label}.node_verdicts: 必须为范围内每个节点提供唯一结论")
    if verdict_reviewed != set(reviewed) or verdict_unverified != set(unverified):
        errors.append(f"{label}.node_verdicts: matched/different 与 reviewed_node_ids、unverified 与 unverified_node_ids 必须一致")
    if status in {"compared", "partial"}:
        if not review.get("runtime") or not review.get("viewport"):
            errors.append(f"{label}: 已对照项须填写运行环境和视口")
        if status == "compared" and unverified:
            errors.append(f"{label}: 有未验收节点时不能标 compared")
        if status == "partial" and not unverified:
            errors.append(f"{label}: partial 必须列出未验收节点")
        if status == "partial" and not reviewed:
            errors.append(f"{label}: 没有任何逐项核对节点时应标 unavailable")
        evidence = review.get("evidence_by_node")
        if not isinstance(evidence, list):
            errors.append(f"{label}.evidence_by_node: 每个已核对元素都需要独立局部证据")
            evidence = []
        evidence_ids = []
        evidence_paths = []
        for evidence_index, item in enumerate(evidence):
            evidence_label = f"{label}.evidence_by_node[{evidence_index}]"
            if not isinstance(item, dict) or not item.get("node_id"):
                errors.append(f"{evidence_label}: 需要 node_id 和局部证据路径")
                continue
            evidence_ids.append(item["node_id"])
            evidence_paths.append(item.get("path"))
            _relative_file(output_root, item.get("path"), f"{evidence_label}.path", errors)
        if set(evidence_ids) != set(reviewed) or len(evidence_ids) != len(set(evidence_ids)):
            errors.append(f"{label}.evidence_by_node: 必须和 reviewed_node_ids 一对一对应")
        if len(evidence_paths) != len(set(evidence_paths)):
            errors.append(f"{label}.evidence_by_node: 每个元素需有独立局部证据文件，不能用一张总图复用")
        checks = review.get("checks")
        if not isinstance(checks, dict):
            errors.append(f"{label}.checks: 必须逐类记录复核项")
        else:
            if set(checks.get("node_ids", [])) != set(reviewed):
                errors.append(f"{label}.checks.node_ids: 必须与已逐项核对的节点完全一致")
            required = set(checks.get("required", []))
            completed = set(checks.get("completed", []))
            n_a = checks.get("not_applicable", {})
            if required != REVIEW_CHECKS:
                errors.append(f"{label}.checks.required: 必须声明完整复核项 {sorted(REVIEW_CHECKS)}")
            if completed - REVIEW_CHECKS or (isinstance(n_a, dict) and set(n_a) - REVIEW_CHECKS):
                errors.append(f"{label}.checks: 存在未知复核项")
            if not isinstance(n_a, dict) or completed & set(n_a):
                errors.append(f"{label}.checks: 每项必须在 completed 或 not_applicable 中且不能重复")
            if REVIEW_CHECKS - completed - set(n_a if isinstance(n_a, dict) else {}):
                errors.append(f"{label}.checks: 存在未完成检查项")
            if not isinstance(n_a, dict) or any(not n_a.get(key) for key in n_a):
                errors.append(f"{label}.checks.not_applicable: 不适用项必须逐项说明理由")
    elif status == "unavailable":
        if not review.get("reason"):
            errors.append(f"{label}.reason: 无法核对时说明原因")
        if reviewed:
            errors.append(f"{label}: unavailable 不得声称已核对节点")
        checks = review.get("checks")
        if not isinstance(checks, dict) or checks.get("node_ids") != []:
            errors.append(f"{label}.checks: unavailable 必须使用空 node_ids")
        if review.get("evidence_by_node") not in ([], None):
            errors.append(f"{label}.evidence_by_node: unavailable 不能附已核对元素证据")
    else:
        errors.append(f"{label}.status: 标记 compared 或 unavailable")


def validate(data, output_root, stage):
    errors = []
    if not isinstance(data, dict) or data.get("schema_version") != 3:
        version = data.get("schema_version") if isinstance(data, dict) else None
        return [f"清单版本 {version!r} 不受支持；请复制当前 schema_version 3 模板重建，旧版清单缺少逐节点结论，不能用于宣称完成"]

    design = data.get("design")
    if not isinstance(design, dict):
        return ["design: 必须是对象"]
    project_value = data.get("project_root")
    if not isinstance(project_value, str) or not project_value or Path(project_value).is_absolute():
        errors.append("project_root: 必须填写相对清单目录的项目路径")
        project_root = output_root
    else:
        project_root = (output_root / project_value).resolve()
        if not project_root.is_dir():
            errors.append("project_root: 项目目录不存在")
    for field in ("figma_url", "page", "version", "units"):
        if not isinstance(design.get(field), str) or not design[field].strip():
            errors.append(f"design.{field}: 必须填写真实依据")
    _validate_instructions(design, errors)
    snapshot_nodes = _read_node_snapshot(output_root, design, errors)
    exports = _read_export_manifest(output_root, design, errors)

    inventory = design.get("inventory")
    if not isinstance(inventory, list) or not inventory or len(inventory) != design.get("node_count"):
        errors.append("design.inventory: 必须逐节点列出，条目数与核实后的 node_count 一致")
        inventory = inventory if isinstance(inventory, list) else []
    node_by_id = {}
    for index, node in enumerate(inventory):
        label = f"design.inventory[{index}]"
        if not isinstance(node, dict) or not isinstance(node.get("id"), str) or not node["id"]:
            errors.append(f"{label}: 缺少设计节点 ID")
            continue
        if node["id"] in node_by_id:
            errors.append(f"{label}: 重复节点 ID {node['id']}")
        node_by_id[node["id"]] = node
        for field in ("parent_id", "name", "kind", "visibility_status", "design_status", "layout_status", "export_status", "export_settings", "rendering"):
            if field not in node:
                errors.append(f"{label}: 缺少 {field}")
        if node.get("visibility_status") not in {"read", "unavailable"}:
            errors.append(f"{label}.visibility_status: 必须记录实际可见性或 unavailable")
        if node.get("visibility_status") == "unavailable" and node.get("visible") is not None:
            errors.append(f"{label}.visible: 可见性不可读时必须为 null")
        if node.get("visibility_status") == "read" and not isinstance(node.get("visible"), bool):
            errors.append(f"{label}.visible: 必须记录真实 true/false")
        if node.get("design_status") not in NODE_STATES or node.get("layout_status") not in NODE_STATES:
            errors.append(f"{label}: design_status/layout_status 必须记录 read、unavailable 或 not_applicable")
        if node.get("design_status") == "read":
            bbox = node.get("bbox")
            if not isinstance(bbox, dict) or not all(isinstance(bbox.get(k), (int, float)) for k in ("x", "y", "width", "height")):
                errors.append(f"{label}.bbox: read 状态必须有实际边界值")
        if node.get("layout_status") == "read" and not isinstance(node.get("layout"), dict):
            errors.append(f"{label}.layout: read 状态必须记录布局属性")
        if node.get("export_status") not in NODE_STATES:
            errors.append(f"{label}.export_status: 记录导出属性读取状态")
        if node.get("export_status") == "read" and not isinstance(node.get("export_settings"), list):
            errors.append(f"{label}.export_settings: read 状态必须为列表")
        if (node.get("visibility_status") != "read" or node.get("design_status") != "read" or node.get("layout_status") != "read" or node.get("export_status") != "read") and not node.get("reason"):
            errors.append(f"{label}.reason: 未读取/不适用属性说明原因")
    for node in inventory:
        if not isinstance(node, dict):
            continue
        parent_id = node.get("parent_id")
        if parent_id is not None and parent_id not in node_by_id:
            errors.append(f"design.inventory: 节点 {node.get('id')} 的父节点不在清单中")
        source = snapshot_nodes.get(node.get("id"))
        if source is None:
            errors.append(f"design.inventory: 节点 {node.get('id')} 不在保存的 Figma 节点读取结果中")
            continue
        for field in ("parent_id", "name", "kind", "visibility_status", "visible", "design_status", "layout_status", "export_status"):
            if node.get(field) != source.get(field):
                errors.append(f"design.inventory[{node.get('id')}].{field}: 与保存的 Figma 节点读取结果不一致")
        for field, status_field in (("bbox", "design_status"), ("layout", "layout_status"), ("export_settings", "export_status")):
            if node.get(status_field) == "read" and node.get(field) != source.get(field):
                errors.append(f"design.inventory[{node.get('id')}].{field}: 与保存的 Figma 节点读取结果不一致")
    if set(snapshot_nodes) != set(node_by_id):
        errors.append("design.inventory: 必须和保存的 Figma 节点读取结果逐 ID 一一对应")
    for index, node in enumerate(inventory):
        if isinstance(node, dict):
            _validate_rendering(node, node_by_id, exports, project_root, output_root, index, errors)

    targets = data.get("targets")
    if not isinstance(targets, list) or not targets:
        errors.append("targets: 至少列出一个平台/设备/目标状态")
        targets = []
    target_by_id = {}
    expected_pairs = set()
    for index, target in enumerate(targets):
        label = f"targets[{index}]"
        if not isinstance(target, dict) or not all(target.get(k) for k in ("id", "platform", "device", "viewport")):
            errors.append(f"{label}: 需要 id、platform、device、viewport")
            continue
        if target["id"] in target_by_id:
            errors.append(f"{label}.id: 重复目标 ID")
        target_by_id[target["id"]] = target
        states = target.get("states")
        if not isinstance(states, list) or not states:
            errors.append(f"{label}.states: 至少列出一个实际目标状态")
            continue
        state_ids = set()
        for state in states:
            if not isinstance(state, dict) or not state.get("id") or not state.get("name"):
                errors.append(f"{label}.states: 每个状态需要稳定 id 和名称")
                continue
            if state["id"] in state_ids:
                errors.append(f"{label}.states: 重复状态 ID")
            state_ids.add(state["id"])
            expected_pairs.add((target["id"], state["id"]))

    scope = _node_scope(inventory)
    if stage == "design":
        if errors:
            return errors
        return []

    modules = data.get("modules")
    if not isinstance(modules, list) or not modules:
        errors.append("modules: 必须逐模块映射设计节点和目标状态")
        modules = []
    module_by_id = {}
    assigned = {}
    for index, module in enumerate(modules):
        label = f"modules[{index}]"
        if not isinstance(module, dict) or not module.get("id"):
            errors.append(f"{label}: 缺少模块 ID")
            continue
        mid = module["id"]
        if mid in module_by_id:
            errors.append(f"{label}.id: 重复模块 ID")
        module_by_id[mid] = module
        ids = module.get("design_node_ids")
        if not isinstance(ids, list) or not ids or len(ids) != len(set(ids)):
            errors.append(f"{label}.design_node_ids: 需列出唯一节点 ID")
            ids = []
        for node_id in ids:
            if node_id not in scope:
                errors.append(f"{label}.design_node_ids: {node_id} 不在可见/可见性未知范围内")
            if node_id in assigned:
                errors.append(f"节点 {node_id} 被重复分配给 {assigned[node_id]} 和 {mid}")
            assigned[node_id] = mid
        if module.get("status") not in {"complete", "partial", "blocked"}:
            errors.append(f"{label}.status: 标记 complete、partial 或 blocked")
        if module.get("status") in {"partial", "blocked"} and not module.get("reason"):
            errors.append(f"{label}.reason: partial/blocked 时说明缺口")
        source_files = module.get("source_files", [])
        if not isinstance(source_files, list) or not source_files:
            errors.append(f"{label}.source_files: 列出本模块真实源码")
        else:
            for source in source_files:
                _relative_file(project_root, source, f"{label} 源码", errors)
        comparisons = module.get("comparisons")
        if not isinstance(comparisons, list):
            errors.append(f"{label}.comparisons: 每个目标状态分别记录运行对照")
            comparisons = []
        actual_pairs = set()
        module_scope = set(ids) & scope
        for review_index, review in enumerate(comparisons):
            review_label = f"{label}.comparisons[{review_index}]"
            if not isinstance(review, dict):
                errors.append(f"{review_label}: 格式错误")
                continue
            pair = (review.get("target_id"), review.get("state_id"))
            if pair not in expected_pairs:
                errors.append(f"{review_label}: 引用了未声明目标状态 {pair}")
            if pair in actual_pairs:
                errors.append(f"{review_label}: 目标状态重复")
            actual_pairs.add(pair)
            _validate_review(review, review_label, module_scope, output_root, errors)
        review_statuses = {review.get("status") for review in comparisons if isinstance(review, dict)}
        if module.get("status") == "complete" and review_statuses != {"compared"}:
            errors.append(f"{label}: complete 需要所有目标状态逐项对照完成")
        if module.get("status") == "blocked" and review_statuses != {"unavailable"}:
            errors.append(f"{label}: blocked 需要所有目标状态都记录 unavailable")
        if module.get("status") == "partial" and not review_statuses.intersection({"partial", "unavailable"}):
            errors.append(f"{label}: partial 必须有未验收或无法运行的目标状态")
        if stage in {"implementation", "final"} and actual_pairs != expected_pairs:
            errors.append(f"{label}.comparisons: 必须覆盖每个声明目标状态；缺少 {sorted(expected_pairs - actual_pairs)}")
    if stage in {"implementation", "final"}:
        missing = scope - set(assigned)
        if missing:
            errors.append("modules: 可见/可见性未知节点未映射 " + ", ".join(sorted(missing)))

    if stage != "final":
        return errors
    final = data.get("final")
    if not isinstance(final, dict):
        return errors + ["final: 必须是对象"]
    if final.get("review_complete") is not True or final.get("retested_after_last_change") is not True:
        errors.append("final: 必须确认最后一次修改后完成最终逐项复验")
    digest = _source_digest(project_root, final.get("source_files"), errors)
    if not digest or digest != final.get("source_sha256"):
        errors.append("final.source_sha256: 与当前最终源码不一致")
    final_reviews = final.get("reviews")
    if not isinstance(final_reviews, list):
        errors.append("final.reviews: 每个目标状态都需要独立最终验收记录")
        final_reviews = []
    final_pairs = set()
    for index, review in enumerate(final_reviews):
        label = f"final.reviews[{index}]"
        if not isinstance(review, dict):
            errors.append(f"{label}: 格式错误")
            continue
        pair = (review.get("target_id"), review.get("state_id"))
        if pair not in expected_pairs:
            errors.append(f"{label}: 引用了未声明目标状态")
        if pair in final_pairs:
            errors.append(f"{label}: 目标状态重复")
        final_pairs.add(pair)
        _validate_review(review, label, scope, output_root, errors)
        if review.get("status") == "compared" and review.get("unverified_node_ids"):
            errors.append(f"{label}: 有未验收元素时不能标 compared")
    if final_pairs != expected_pairs:
        errors.append(f"final.reviews: 必须覆盖全部目标状态；缺少 {sorted(expected_pairs - final_pairs)}")
    unresolved = final.get("unresolved")
    if not isinstance(unresolved, list):
        errors.append("final.unresolved: 必须是逐项记录列表")
        unresolved = []
    unresolved_ids = set()
    unresolved_by_id = {}
    acceptance_book = _relative_file(output_root, final.get("acceptance_workbook"), "final.acceptance_workbook", errors)
    acceptance_text = _xlsx_text(acceptance_book, "final.acceptance_workbook", errors)
    acceptance_sheet_names = _xlsx_sheet_names(acceptance_book, "final.acceptance_workbook", errors)
    if acceptance_sheet_names != ["验收记录"]:
        errors.append("final.acceptance_workbook: 只能包含一个“验收记录”工作表")
    acceptance_rows, acceptance_image_anchors, acceptance_images = _xlsx_repair_table(
        acceptance_book, "final.acceptance_workbook", errors, sheet_title="验收记录"
    )
    acceptance_headers = [acceptance_rows.get(1, {}).get(column, "") for column in range(1, 7)]
    if acceptance_headers != ["设备", "截图", "问题描述", "优先级", "验收状态", "备注"]:
        errors.append("final.acceptance_workbook: 主表六列必须依次为设备、截图、问题描述、优先级、验收状态、备注")
    for index, issue in enumerate(unresolved):
        label = f"final.unresolved[{index}]"
        if (not isinstance(issue, dict) or not issue.get("id") or not issue.get("reason")
                or issue.get("result") not in {"different", "unverified"}):
            errors.append(f"{label}: 需要稳定 ID、原因以及 different/unverified 结论")
            continue
        if issue["id"] in unresolved_ids:
            errors.append(f"{label}: 问题 ID 重复")
        unresolved_ids.add(issue["id"])
        unresolved_by_id[issue["id"]] = issue
        expected_status = "待修复" if issue["result"] == "different" else "待确认"
        if issue.get("status") != expected_status:
            errors.append(f"{label}.status: {issue['result']} 项必须标为“{expected_status}”")
        if (issue.get("target_id"), issue.get("state_id")) not in expected_pairs:
            errors.append(f"{label}: 必须关联清单中已声明的目标和状态")
        if issue["id"] not in acceptance_text:
            errors.append(f"{label}: 问题 ID 未出现在 UI 验收工作簿中")
        if not isinstance(issue.get("node_ids"), list) or not set(issue["node_ids"]).issubset(scope):
            errors.append(f"{label}.node_ids: 必须映射到清单中的节点")
        row_matches = [(row_number, cells) for row_number, cells in acceptance_rows.items()
                       if row_number > 1 and f"[{issue['id']}]" in str(cells.get(3, ""))]
        if len(row_matches) != 1:
            errors.append(f"{label}: 验收主表中必须且只能有一行描述该问题 ID")
            continue
        row_number, cells = row_matches[0]
        if cells.get(1, "") != issue.get("device", ""):
            errors.append(f"{label}: 验收主表设备与清单不一致")
        if cells.get(4, "") != issue.get("priority", ""):
            errors.append(f"{label}: 验收主表优先级与清单不一致")
        if cells.get(5, "") != expected_status:
            errors.append(f"{label}: 验收主表状态必须为“{expected_status}”")
        screenshot_ref = issue.get("screenshot")
        if issue["result"] == "different" or screenshot_ref:
            screenshot_path = _relative_file(output_root, screenshot_ref,
                                             f"{label}.screenshot", errors)
            if screenshot_path and not _valid_image(screenshot_path):
                errors.append(f"{label}.screenshot: 必须是可读取的局部截图")
            if screenshot_path and (row_number, 2) not in acceptance_image_anchors:
                errors.append(f"{label}: 验收表“截图”单元格必须嵌入对应局部图片")
            elif screenshot_path and acceptance_images.get((row_number, 2)) != screenshot_path.read_bytes():
                errors.append(f"{label}: 验收表嵌入图片必须与清单引用的局部截图完全一致")
        elif issue["result"] == "unverified":
            errors.append(f"{label}: 未验收项须填写可用的局部截图或在原因中说明无法采集")
    referenced_issue_ids = set()
    for row_number, cells in acceptance_rows.items():
        if row_number == 1:
            continue
        description = str(cells.get(3, ""))
        row_issue_ids = re.findall(r"\[([^\]]+)\]", description)
        for issue_id in row_issue_ids:
            if issue_id not in unresolved_ids:
                errors.append(f"验收工作簿第 {row_number} 行含未登记的问题 ID {issue_id}")
        if row_issue_ids:
            referenced_issue_ids.update(row_issue_ids)
    if referenced_issue_ids != unresolved_ids:
        errors.append("final.unresolved 与验收主表问题 ID 必须完全一致")

    verdict_issue_refs = set()
    for review in final_reviews:
        if not isinstance(review, dict):
            continue
        for verdict in review.get("node_verdicts", []):
            if not isinstance(verdict, dict) or verdict.get("result") == "matched":
                continue
            node_id = verdict.get("node_id")
            result = verdict.get("result")
            issue_ids = verdict.get("issue_ids", [])
            if result == "different" and not issue_ids:
                errors.append(f"final.reviews: {node_id} 的 different 结论必须关联问题 ID")
            for issue_id in issue_ids:
                verdict_issue_refs.add(issue_id)
                issue = unresolved_by_id.get(issue_id)
                if not issue:
                    errors.append(f"final.reviews: 节点 {node_id} 引用了未登记问题 {issue_id}")
                    continue
                if issue.get("result") != result:
                    errors.append(f"final.reviews: 问题 {issue_id} 的结论与节点 {node_id} 不一致")
                if (issue.get("target_id"), issue.get("state_id")) != (review.get("target_id"), review.get("state_id")):
                    errors.append(f"final.reviews: 问题 {issue_id} 的目标/状态与节点复核不一致")
                if node_id not in issue.get("node_ids", []):
                    errors.append(f"final.unresolved[{issue_id}].node_ids: 必须包含关联节点 {node_id}")
    if verdict_issue_refs != unresolved_ids:
        errors.append("final.unresolved 与逐节点 different/unverified 结论关联的问题 ID 必须完全一致")
    unverified_final = {node_id for review in final_reviews if isinstance(review, dict)
                       for node_id in review.get("unverified_node_ids", [])}
    unverified_ranges = final.get("unverified_ranges")
    if not isinstance(unverified_ranges, list):
        errors.append("final.unverified_ranges: 未验收范围须逐目标/状态记录原因和节点")
        unverified_ranges = []
    documented_unverified = set()
    for index, item in enumerate(unverified_ranges):
        label = f"final.unverified_ranges[{index}]"
        if (not isinstance(item, dict) or not item.get("reason")
                or (item.get("target_id"), item.get("state_id")) not in expected_pairs
                or not isinstance(item.get("node_ids"), list)):
            errors.append(f"{label}: 需要有效目标/状态、节点 ID 列表和原因")
            continue
        node_ids = set(item["node_ids"])
        if not node_ids.issubset(scope):
            errors.append(f"{label}.node_ids: 节点必须属于设计范围")
        if node_ids & documented_unverified:
            errors.append(f"{label}.node_ids: 未验收节点不能重复登记")
        documented_unverified.update(node_ids)
    if documented_unverified != unverified_final:
        errors.append("final.unverified_ranges 必须且只能覆盖所有未验收节点")
    repairs = final.get("skill_repairs")
    if not isinstance(repairs, list):
        errors.append("final.skill_repairs: 必须列出本轮 Skill 修复的唯一问题 ID；无修复时用空列表")
        repairs = []
    repair_ids = set()
    repaired_book = _relative_file(output_root, final.get("repaired_issues_workbook"), "final.repaired_issues_workbook", errors)
    repaired_text = _xlsx_text(repaired_book, "final.repaired_issues_workbook", errors)
    repaired_rows, repaired_image_anchors, repaired_images = _xlsx_repair_table(
        repaired_book, "final.repaired_issues_workbook", errors
    )
    completed_repairs = [repair for repair in repairs
                         if isinstance(repair, dict) and repair.get("status") == "repaired"]
    if not completed_repairs:
        if "0 项" not in repaired_text:
            errors.append("final.repaired_issues_workbook: 修复数量为零时，主表结论必须明确写出“0 项”")
        overview = _relative_file(output_root, final.get("repaired_overview_evidence"),
                                  "final.repaired_overview_evidence", errors)
        if overview and not _valid_image(overview):
            errors.append("final.repaired_overview_evidence: 必须是可读取的页面截图")
        if overview and not any(payload == overview.read_bytes() for payload in repaired_images.values()):
            errors.append("final.repaired_issues_workbook: 零项修复表必须嵌入 final.repaired_overview_evidence 页面截图")
    for index, repair in enumerate(repairs):
        label = f"final.skill_repairs[{index}]"
        if not isinstance(repair, dict) or not repair.get("id") or repair.get("status") not in {"repaired", "pending"}:
            errors.append(f"{label}: 需要唯一 id 和 repaired/pending 状态")
            continue
        if repair["id"] in repair_ids:
            errors.append(f"{label}: 修复问题 ID 重复")
        repair_ids.add(repair["id"])
        row_matches = [(row_number, cells) for row_number, cells in repaired_rows.items()
                       if str(repair["id"]) in " ".join(str(value) for value in cells.values())]
        workbook_row = None
        if repair.get("status") == "repaired":
            if repair["id"] not in repaired_text:
                errors.append(f"{label}: 已修复问题 ID 未出现在《已修复问题记录》工作簿中")
            if len(row_matches) != 1:
                errors.append(f"{label}: 已修复问题 ID 在主表中必须且只能有一行")
            else:
                workbook_row = row_matches[0][0]
                if row_matches[0][1].get(5, "") != "已修复":
                    errors.append(f"{label}: 清单状态与工作簿修复状态不一致，要求“已修复”")
        else:
            if row_matches:
                errors.append(f"{label}: 待验证问题不能出现在《已修复问题记录》工作簿中")
            if repair["id"] not in unresolved_ids:
                errors.append(f"{label}: 待验证问题必须加入 final.unresolved 和 UI 验收表")
        if not isinstance(repair.get("node_ids"), list) or not repair["node_ids"] or not set(repair["node_ids"]).issubset(scope):
            errors.append(f"{label}.node_ids: 必须关联本轮设计节点")
        if not repair.get("description"):
            errors.append(f"{label}.description: 记录实际差异")
        if repair.get("status") == "repaired":
            visual = repair.get("visual_review")
            if not isinstance(visual, dict) or visual.get("result") != "matched":
                errors.append(f"{label}.visual_review: 标记已修复必须确认设计稿与修复后实际页面逐项吻合")
                visual = {}
            target_id, state_id = visual.get("target_id"), visual.get("state_id")
            if repair["id"] in unresolved_ids:
                errors.append(f"{label}: 同一问题不能同时标记已修复和未解决")
            property_retest = repair.get("property_retest")
            if not isinstance(property_retest, dict) or property_retest.get("result") != "resolved":
                errors.append(f"{label}.property_retest: 必须提供同条件机器复验 resolved 证据")
                property_retest = {}
            if property_retest.get("issue_id") != repair.get("id"):
                errors.append(f"{label}.property_retest.issue_id: 必须与修复问题 ID 一致")
            retest_path = _relative_file(output_root, property_retest.get("report"),
                                         f"{label}.property_retest.report", errors)
            if retest_path:
                try:
                    retest_report = json.loads(retest_path.read_text(encoding="utf-8"))
                    retest_items = [item for item in retest_report.get("retest", [])
                                    if item.get("id") == repair.get("id")]
                    history_items = [item for item in retest_report.get("issue_history", [])
                                     if item.get("finding", {}).get("id") == repair.get("id")]
                    if not any(item.get("result") == "resolved" for item in retest_items + history_items):
                        errors.append(f"{label}.property_retest.report: 机器报告没有该问题同条件 resolved 复验记录")
                except (OSError, json.JSONDecodeError, AttributeError, TypeError) as exc:
                    errors.append(f"{label}.property_retest.report: 无法读取复验 JSON：{exc}")
            final_review = next((review for review in final_reviews if isinstance(review, dict)
                                 and review.get("target_id") == target_id
                                 and review.get("state_id") == state_id), None)
            node_ids = set(repair.get("node_ids", []))
            if not target_id or not state_id or not final_review:
                errors.append(f"{label}.visual_review: 必须关联本轮最终验收的目标和状态")
            if (property_retest.get("target_id") != target_id
                    or property_retest.get("state_id") != state_id):
                errors.append(f"{label}.property_retest: 复验目标和状态必须与最终视觉复核一致")
            elif (final_review.get("status") != "compared"
                  or not node_ids.issubset(set(final_review.get("reviewed_node_ids", [])))
                  or node_ids.intersection(final_review.get("unverified_node_ids", []))):
                errors.append(f"{label}.visual_review: 修复节点必须在对应最终状态中逐项核验且无未验收项")
            if not node_ids.issubset(set(visual.get("reviewed_node_ids", []))):
                errors.append(f"{label}.visual_review.reviewed_node_ids: 必须覆盖该修复关联的全部设计节点")
            node_reviews = visual.get("node_reviews")
            if not isinstance(node_reviews, list):
                errors.append(f"{label}.visual_review.node_reviews: 必须逐节点记录设计稿和实际运行的核验结果")
                node_reviews = []
            node_review_ids = [item.get("node_id") for item in node_reviews if isinstance(item, dict)]
            if set(node_review_ids) != node_ids or len(node_review_ids) != len(set(node_review_ids)):
                errors.append(f"{label}.visual_review.node_reviews: 必须与修复关联节点一对一对应")
            final_node_paths = {item.get("node_id"): item.get("path")
                                for item in (final_review or {}).get("evidence_by_node", [])
                                if isinstance(item, dict)}
            for node_review in node_reviews:
                if not isinstance(node_review, dict) or node_review.get("result") != "matched":
                    errors.append(f"{label}.visual_review.node_reviews: 每个设计节点都必须明确标记 matched")
                    continue
                design_path = _relative_file(output_root, node_review.get("design_evidence"),
                                             f"{label}.visual_review.node_reviews.design_evidence", errors)
                actual_node_path = _relative_file(output_root, node_review.get("actual_evidence"),
                                                  f"{label}.visual_review.node_reviews.actual_evidence", errors)
                if design_path and not _valid_image(design_path):
                    errors.append(f"{label}.visual_review.node_reviews.design_evidence: 必须是可读取的设计稿截图")
                if actual_node_path and not _valid_image(actual_node_path):
                    errors.append(f"{label}.visual_review.node_reviews.actual_evidence: 必须是可读取的实际运行截图")
                if final_node_paths.get(node_review.get("node_id")) != node_review.get("actual_evidence"):
                    errors.append(f"{label}.visual_review.node_reviews.actual_evidence: 必须和最终验收该节点的运行证据一致")
            before_path = _relative_file(output_root, repair.get("before_evidence"), f"{label}.before_evidence", errors)
            after_path = _relative_file(output_root, repair.get("after_evidence"), f"{label}.after_evidence", errors)
            design_path = _relative_file(output_root, visual.get("design_evidence"), f"{label}.visual_review.design_evidence", errors)
            actual_path = _relative_file(output_root, visual.get("actual_evidence"), f"{label}.visual_review.actual_evidence", errors)
            comparison_path = _relative_file(output_root, visual.get("comparison_evidence"),
                                             f"{label}.visual_review.comparison_evidence", errors)
            for evidence_label, evidence_path in (("before_evidence", before_path), ("after_evidence", after_path),
                                                  ("visual_review.design_evidence", design_path),
                                                  ("visual_review.actual_evidence", actual_path),
                                                  ("visual_review.comparison_evidence", comparison_path)):
                if evidence_path and not _valid_image(evidence_path):
                    errors.append(f"{label}.{evidence_label}: 必须是可读取的截图图片文件")
            if repair.get("after_evidence") != visual.get("comparison_evidence"):
                errors.append(f"{label}.after_evidence: 必须对应已视觉核验的设计稿和实际运行并排图")
            if final_review:
                runtime_paths = {item.get("path") for item in final_review.get("evidence_by_node", [])
                                 if isinstance(item, dict) and item.get("node_id") in node_ids}
                if visual.get("actual_evidence") not in runtime_paths:
                    errors.append(f"{label}.visual_review.actual_evidence: 必须引用对应最终运行状态的节点实采图")
            if workbook_row is not None:
                if (workbook_row, 2) not in repaired_image_anchors:
                    errors.append(f"{label}: “修复前”单元格必须嵌入本轮前的实际局部截图")
                elif before_path and repaired_images.get((workbook_row, 2)) != before_path.read_bytes():
                    errors.append(f"{label}: “修复前”单元格图片必须与 before_evidence 完全一致")
                if (workbook_row, 3) not in repaired_image_anchors:
                    errors.append(f"{label}: “修复后”单元格必须嵌入设计稿与实际运行结果的对照图")
                elif comparison_path and repaired_images.get((workbook_row, 3)) != comparison_path.read_bytes():
                    errors.append(f"{label}: “修复后”单元格图片必须与 visual_review.comparison_evidence 完全一致")
        elif not repair.get("reason"):
            errors.append(f"{label}.reason: pending 项说明证据或复验缺口")
    for row_number, cells in repaired_rows.items():
        if row_number == 1 or not any(cells.values()):
            continue
        if not re.search(r"\[[^\]]+\]", str(cells.get(4, ""))):
            row_text = " ".join(str(value) for value in cells.values())
            if "修复结论" not in row_text and "页面对照样例（不计为修复项）" not in row_text:
                errors.append(f"《已修复问题记录》主表第 {row_number} 行缺少稳定问题 ID 或明确的非问题说明")
            continue
        matched = any(isinstance(repair, dict) and repair.get("status") == "repaired"
                      and str(repair.get("id")) in " ".join(str(value) for value in cells.values())
                      for repair in repairs)
        if cells.get(5) != "已修复":
            errors.append(f"《已修复问题记录》表格第 {row_number} 行不是已完成修复的内容；待验证问题须放入 UI 验收表")
        elif not matched:
            errors.append(f"《已修复问题记录》表格第 {row_number} 行标记了“已修复”，但 final.skill_repairs 没有对应的视觉核验记录")
    return errors


def main(argv=None):
    parser = argparse.ArgumentParser(description="检查 UI 还原的逐节点、逐状态证据记录")
    parser.add_argument("--checklist", required=True, type=Path)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--stage", choices=("design", "implementation", "final"))
    action.add_argument("--print-source-hash", action="store_true")
    args = parser.parse_args(argv)
    checklist = args.checklist.resolve()
    try:
        data = json.loads(checklist.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        parser.exit(2, f"清单读取失败：{exc}\n")
    if args.print_source_hash:
        errors = []
        project_root = (checklist.parent / data.get("project_root", ".")).resolve()
        digest = _source_digest(project_root, data.get("final", {}).get("source_files", []), errors)
        if errors:
            parser.exit(2, "\n".join(errors) + "\n")
        print(digest)
        return 0
    try:
        errors = validate(data, checklist.parent, args.stage)
    except (TypeError, AttributeError, KeyError, ValueError) as exc:
        parser.exit(2, f"清单字段类型错误：{exc}\n")
    if errors:
        print(f"{args.stage} 门禁未通过：")
        for error in errors:
            print(f"- {error}")
        return 1
    counts = {"nodes": len(data["design"]["inventory"]), "targets": len(data["targets"]),
              "states": sum(len(target["states"]) for target in data["targets"])}
    scope = _node_scope(data["design"]["inventory"])
    if args.stage == "final":
        reviews = data["final"]["reviews"]
        reviewed = sum(len(review["reviewed_node_ids"]) for review in reviews)
        unverified = sum(len(review["unverified_node_ids"]) for review in reviews)
        repaired = sum(item.get("status") == "repaired" for item in data["final"]["skill_repairs"])
        pending = sum(item.get("status") == "pending" for item in data["final"]["skill_repairs"])
        print(f"final 门禁通过：{len(scope)} 个范围节点；{counts['targets']} 个目标、{counts['states']} 个目标状态；{reviewed} 个节点状态实例已逐项核对，{unverified} 个未验收；Skill 修复记录 {repaired} 项已复验、{pending} 项待验证；遗留/待确认记录 {len(data['final']['unresolved'])} 项。该结果只确认记录完整，不证明视觉结论。")
    else:
        print(f"{args.stage} 门禁通过：清单记录 {counts['nodes']} 个设计节点、{counts['targets']} 个目标、{counts['states']} 个目标状态，范围节点 {len(scope)} 个。该结果只确认记录完整，不证明视觉结论。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
