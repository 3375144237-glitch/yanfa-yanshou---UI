#!/usr/bin/env python3
"""Validate an evidence-backed UI implementation design contract (schema version 4)."""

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
                value = ref.get("file")
                if ref.get("planned") is True and isinstance(value, str) and not (project_root / value).exists():
                    path = Path(value)
                    if path.is_absolute() or not (project_root / path).resolve().is_relative_to(project_root.resolve()):
                        errors.append(f"{label} 源码映射: 计划文件必须位于项目内")
                else:
                    _relative_file(project_root, value, f"{label} 源码映射", errors)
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


def validate_design(data, output_root):
    errors = []
    if not isinstance(data, dict) or data.get("schema_version") != 4:
        version = data.get("schema_version") if isinstance(data, dict) else None
        return [f"清单版本 {version!r} 不受支持；请复制当前 schema_version 4 模板重建，旧版清单缺少逐节点结论，不能用于宣称完成"]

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

    return errors
