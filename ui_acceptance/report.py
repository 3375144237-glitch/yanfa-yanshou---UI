from __future__ import annotations

import json
from pathlib import Path

from PIL import Image, ImageDraw
from openpyxl import Workbook
from openpyxl.drawing.image import Image as SheetImage
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter


VISIBLE_HEADERS = ["设备", "截图", "问题描述", "优先级", "验收状态", "备注"]
PRIORITIES = ["待评估", "P0", "P1", "P2", "P3"]
STATUSES = ["待确认", "待修复", "修复中", "已修复", "不修复"]
PROPERTY_LABELS = {
    "presence": "元素存在性", "x": "左侧位置", "y": "顶部位置", "width": "宽度", "height": "高度",
    "font_family": "字体", "font_size": "字号", "font_weight": "字重", "line_height": "行高",
    "letter_spacing": "字间距", "color": "文字颜色", "background_color": "背景色",
    "border_radius": "圆角", "border_width": "边框宽度", "padding_top": "上内边距",
    "padding_right": "右内边距", "padding_bottom": "下内边距", "padding_left": "左内边距",
    "gap": "元素间距", "text": "文案",
}
LOGICAL_PIXEL_PROPERTIES = {
    "x", "y", "width", "height", "font_size", "line_height", "letter_spacing", "border_radius", "border_width",
    "padding_top", "padding_right", "padding_bottom", "padding_left", "gap",
}


def text(value):
    return json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else "" if value is None else str(value)


def safe_cell(value):
    value = text(value)
    return "'" + value if value.startswith(("=", "+", "-", "@", "\t", "\r")) else value


def _shown(value):
    return "未读取" if value is None else text(value)


def _measured(prop, value):
    shown = _shown(value)
    if prop in LOGICAL_PIXEL_PROPERTIES and isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"{shown} logical_px"
    return shown


def _description(result, finding):
    issue_id = finding.get("id", "未编号")
    element = finding.get("element_path") or finding.get("element") or finding.get("design_id") or "未定位元素"
    prop = PROPERTY_LABELS.get(finding.get("property"), finding.get("property") or "未确认属性")
    location = f"{result.get('case')} / {result.get('state')} / {element}"
    expected, actual = _measured(finding.get("property"), finding.get("expected")), _measured(finding.get("property"), finding.get("actual"))
    if finding.get("status") == "confirmed":
        body = f"{location}的{prop}不一致：设计要求{expected}，实际为{actual}"
        if finding.get("delta") is not None:
            body += f"，差值{_measured(finding.get('property'), finding['delta'])}"
    else:
        reason = finding.get("reason") or "元素映射或设计依据尚未确认"
        body = f"{location}的{prop}存在待确认差异：设计值{expected}，实际采集值{actual}；{reason}"
    evidence_path = finding.get("evidence")
    if evidence_path:
        body += f" · 来源截图：{evidence_path}"
    else:
        body += " · 来源截图：未采集"
    return f"[{issue_id}] {body}。"


def _device_name(result):
    environment = result.get("context", {}).get("environment", {})
    device = environment.get("device")
    if device and device != "unspecified":
        return device
    platform = str(result.get("actual", {}).get("platform") or "未声明").lower()
    return {
        "ios": "IOS", "iphone": "IOS", "ipad": "PAD", "android": "安卓", "harmony": "鸿蒙",
        "harmonyos": "鸿蒙", "pc": "PC", "desktop": "PC", "pad": "PAD", "tablet": "PAD",
    }.get(platform, f"设备未声明（{platform}）")


def _status(finding):
    status = finding.get("workflow_status")
    if status in STATUSES:
        return status
    return "待修复" if finding.get("status") == "confirmed" else "待确认"


def evidence(design_image, actual_image, finding, destination):
    """Save only the affected design/runtime region as a paired evidence crop."""
    if not design_image or not actual_image:
        return None
    boxes = [finding["design_bbox"], finding["actual_bbox"]]
    padding = 16
    common_origin = finding["property"] in ("x", "y", "width", "height", "presence")
    left_edge = min(b["x"] for b in boxes)
    top_edge = min(b["y"] for b in boxes)
    width = int(max(b["x"] + b["width"] for b in boxes) - left_edge if common_origin else max(b["width"] for b in boxes)) + 2 * padding
    height = int(max(b["y"] + b["height"] for b in boxes) - top_edge if common_origin else max(b["height"] for b in boxes)) + 2 * padding
    canvas = Image.new("RGB", (width * 2 + 16, height), "#eef2f6")
    for index, (path, box) in enumerate(zip((design_image, actual_image), boxes)):
        with Image.open(path) as source:
            origin_x = left_edge if common_origin else box["x"]
            origin_y = top_edge if common_origin else box["y"]
            left, top = int(origin_x - padding), int(origin_y - padding)
            # Keep edge elements readable without filling the crop with black pixels.
            crop = Image.new("RGB", (width, height), "#eef2f6")
            clipped = source.convert("RGB").crop((max(0, left), max(0, top), min(source.width, left + width), min(source.height, top + height)))
            crop.paste(clipped, (max(0, -left), max(0, -top)))
        if index == 1:
            x, y = box["x"] - left, box["y"] - top
            ImageDraw.Draw(crop).rectangle((max(0, x), max(0, y), min(width-2, x+box["width"]),
                                           min(height-2, y+box["height"])), outline="#d92d20", width=2)
        canvas.paste(crop, (index * (width + 16), 0))
    canvas.thumbnail((1200, 900), Image.Resampling.LANCZOS)
    canvas.save(destination)
    return destination


def _crop_actual(source_path, bbox, viewport, destination):
    if not source_path or not bbox or not viewport or not viewport.get("width") or not viewport.get("height"):
        return None
    with Image.open(source_path) as source:
        scale_x, scale_y = source.width / viewport["width"], source.height / viewport["height"]
        padding = 16
        left = round(bbox["x"] * scale_x) - padding
        top = round(bbox["y"] * scale_y) - padding
        right = round((bbox["x"] + bbox["width"]) * scale_x) + padding
        bottom = round((bbox["y"] + bbox["height"]) * scale_y) + padding
        left, top = max(0, left), max(0, top)
        right, bottom = min(source.width, right), min(source.height, bottom)
        if right <= left or bottom <= top:
            return None
        source.crop((left, top, right, bottom)).convert("RGB").save(destination)
    return destination


def _repair_rows(result, previous_session, actual_image, actual_snapshot, evidence_dir):
    if not previous_session:
        return []
    previous_session = Path(previous_session)
    old_actual_image = previous_session / "actual.png"
    history = {entry.get("finding", {}).get("id"): entry for entry in result.get("issue_history", [])}
    current_actual = {item.get("id"): item for item in actual_snapshot.get("elements", [])}
    checks = {item.get("id"): item for item in result.get("checks", [])}
    rows = []
    for retest in result.get("retest", []):
        if retest.get("result") != "resolved":
            continue
        issue_id = retest.get("id")
        old = history.get(issue_id, {}).get("finding", {})
        check = checks.get(issue_id, {})
        runtime = current_actual.get(old.get("actual_id"))
        before_path = after_path = None
        old_viewport = history.get(issue_id, {}).get("context", {}).get("viewport")
        if old_actual_image.is_file() and old.get("actual_bbox"):
            before_path = _crop_actual(old_actual_image, old["actual_bbox"], old_viewport,
                                       evidence_dir / f"{issue_id}-before.png")
        if actual_image and runtime and runtime.get("bbox"):
            after_path = _crop_actual(actual_image, runtime["bbox"], actual_snapshot.get("viewport"),
                                      evidence_dir / f"{issue_id}-after.png")
        note_parts = []
        if before_path is None:
            note_parts.append("缺少修复前局部截图证据")
        if after_path is None:
            note_parts.append("缺少修复后局部截图证据")
        if before_path is None or after_path is None:
            description = f"[{issue_id}] 同条件复验状态为已解决，但前后局部截图不完整；缺少的证据需补采。"
        else:
            expected = _measured(old.get("property"), check.get("expected"))
            before = _measured(old.get("property"), old.get("actual"))
            after = _measured(old.get("property"), check.get("actual"))
            prop = PROPERTY_LABELS.get(old.get("property"), old.get("property") or "未确认属性")
            source = old.get("source_hint") or "源码位置未登记"
            description = (f"[{issue_id}] {old.get('element_path') or old.get('element') or retest.get('element')}的{prop}："
                           f"设计要求{expected}，修复前{before}，修复后{after}；源码位置：{source}；同条件复验通过。")
        element = old.get("element_path") or old.get("element") or retest.get("element") or "未定位元素"
        position = " / ".join(value for value in (result.get("case"), result.get("state"), _device_name(result), element) if value)
        rows.append({"id": issue_id, "position": position, "before": before_path, "after": after_path,
                     "description": description, "status": "已修复" if not note_parts else "待验证",
                     "note": "；".join(note_parts)})
    return rows


def export(result, session, design_image=None, actual_image=None, *, xlsx=False, previous_session=None, actual_snapshot=None):
    session = Path(session)
    evidence_dir = session / "evidence"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    images = {}
    for finding in result["findings"]:
        path = evidence_dir / (finding["id"] + ".png")
        if evidence(design_image, actual_image, finding, path):
            images[finding["id"]] = path
            finding["evidence"] = str(path.relative_to(session))
    (session / "review.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (session / "suggested-mappings.json").write_text(json.dumps(result["suggested_mappings"], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if xlsx:
        repairs = _repair_rows(result, previous_session, actual_image, actual_snapshot or {}, evidence_dir)
        write_xlsx(result, session / "issues.xlsx", images)
        write_repair_xlsx(result, session / "已修复问题记录.xlsx", repairs)


def _add_table_style(sheet, header_color="263746"):
    header_fill = PatternFill("solid", fgColor=header_color)
    header_font = Font(color="FFFFFF", bold=True)
    thin_gray = Side(style="thin", color="D5DCE2")
    for cell in sheet[1]:
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = Border(bottom=thin_gray)
    sheet.row_dimensions[1].height = 30
    for row in sheet.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(vertical="center", wrap_text=True)
            cell.border = Border(bottom=thin_gray)
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions


def write_repair_xlsx(result, destination, repairs):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "已修复问题记录"
    sheet.append(["位置", "修复前", "修复后", "问题描述", "修复状态", "备注"])
    seen = set()
    unique_repairs = []
    for repair in repairs:
        issue_id = repair.get("id")
        if not issue_id or issue_id in seen:
            continue
        seen.add(issue_id)
        unique_repairs.append(repair)
    for row_index, repair in enumerate(unique_repairs, 2):
        sheet.append([safe_cell(repair.get("position")), "", "", safe_cell(repair.get("description")),
                      safe_cell(repair.get("status") or "待验证"), safe_cell(repair.get("note", ""))])
        for column, key in ((2, "before"), (3, "after")):
            path = repair.get(key)
            if path and Path(path).is_file():
                image = SheetImage(str(path))
                scale = min(240 / image.width, 120 / image.height, 1)
                image.width = max(1, int(image.width * scale))
                image.height = max(1, int(image.height * scale))
                sheet.add_image(image, f"{get_column_letter(column)}{row_index}")
            else:
                sheet.cell(row_index, column, "缺少局部截图证据")
        sheet.row_dimensions[row_index].height = 92
    _add_table_style(sheet, header_color="B6B6FF")
    for column, width in {"A": 34, "B": 36, "C": 36, "D": 74, "E": 16, "F": 38}.items():
        sheet.column_dimensions[column].width = width

    summary = workbook.create_sheet("修复统计")
    summary.append(["统计项", "数量/说明"])
    summary.append(["已登记修复项数", "=COUNTA('已修复问题记录'!A2:A1048576)"])
    summary.append(["已修复项数", '=COUNTIF(\'已修复问题记录\'!E2:E1048576,"已修复")'])
    summary.append(["自动复验确认数", len(unique_repairs)])
    summary.append(["页面/状态", safe_cell(f"{result.get('case')} / {result.get('state')}")])
    summary.append(["统计说明", "主表每个稳定问题 ID 只保留一行；实现 Skill 应补录未被自动复验覆盖的修复项。缺少证据或复测时不得填为已修复。"])
    _add_table_style(summary)
    summary.column_dimensions["A"].width = 28
    summary.column_dimensions["B"].width = 96
    workbook.calculation.fullCalcOnLoad = True
    workbook.calculation.forceFullCalc = True
    workbook.calculation.calcMode = "auto"
    workbook.save(destination)


def write_xlsx(result, destination, images):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "验收记录"
    # Keep the reference repository's six visible columns. The stable ID is
    # retained in a hidden key column and at the beginning of each description.
    sheet.append(VISIBLE_HEADERS + ["问题ID"])
    device = _device_name(result)
    for row_index, finding in enumerate(result["findings"], 2):
        issue_id = finding["id"]
        image_path = images.get(issue_id)
        description = _description(result, finding)
        priority = finding.get("priority")
        if priority not in PRIORITIES:
            priority = "待评估"
        row = [device, "", description, priority, _status(finding), finding.get("note", ""), issue_id]
        sheet.append([safe_cell(value) for value in row])
        if image_path:
            image = SheetImage(str(image_path))
            scale = min(190 / image.width, 140 / image.height, 1)
            image.width = max(1, int(image.width * scale))
            image.height = max(1, int(image.height * scale))
            sheet.add_image(image, f"B{row_index}")
            sheet.row_dimensions[row_index].height = 108
        else:
            sheet.cell(row_index, 2, "未采集")
    _add_table_style(sheet)
    sheet.column_dimensions["A"].width = 16
    sheet.column_dimensions["B"].width = 32
    sheet.column_dimensions["C"].width = 54
    sheet.column_dimensions["D"].width = 13
    sheet.column_dimensions["E"].width = 15
    sheet.column_dimensions["F"].width = 36
    sheet.column_dimensions["G"].hidden = True
    sheet.auto_filter.ref = f"A1:F{max(sheet.max_row, 1)}"
    priorities = DataValidation(type="list", formula1='"' + ",".join(PRIORITIES) + '"', allow_blank=True)
    statuses = DataValidation(type="list", formula1='"' + ",".join(STATUSES) + '"', allow_blank=True)
    sheet.add_data_validation(priorities)
    sheet.add_data_validation(statuses)
    if sheet.max_row >= 2:
        priorities.add(f"D2:D{sheet.max_row}")
        statuses.add(f"E2:E{sheet.max_row}")

    detail = workbook.create_sheet("问题详情")
    detail.append(["问题ID", "问题类别", "影响页面/状态", "本条证据页面/状态", "设计依据", "预期", "实际", "差异/测量", "修复建议", "证据图"])
    for finding in result["findings"]:
        basis = " · ".join(value for value in (
            f"节点 {finding.get('design_id')}" if finding.get("design_id") else "",
            finding.get("element_path"), finding.get("figma_url"),
        ) if value)
        recommendation = finding.get("recommendation", "")
        if finding.get("source_hint"):
            recommendation = f"已核实源码位置：{finding['source_hint']}；{recommendation}"
        detail.append([safe_cell(value) for value in (
            finding.get("id"), PROPERTY_LABELS.get(finding.get("property"), finding.get("property")),
            f"{result.get('case')} / {result.get('state')}", f"{result.get('case')} / {result.get('state')} · {device}",
            basis, finding.get("expected"), finding.get("actual"), finding.get("delta"), recommendation, finding.get("evidence"),
        )])
    _add_table_style(detail)
    for column, width in {"A": 24, "B": 20, "C": 28, "D": 32, "E": 42, "F": 24, "G": 24, "H": 20, "I": 48, "J": 34}.items():
        detail.column_dimensions[column].width = width

    coverage = workbook.create_sheet("覆盖汇总")
    coverage.append(["设备", "页面/状态", "设计版本", "设计元素", "检查项", "已核实", "通过", "差异", "未验收", "截图证据", "设备信息", "验收范围"])
    cov = result.get("coverage", {})
    coverage.append([safe_cell(value) for value in (
        device, f"{result.get('case')} / {result.get('state')}", result.get("design", {}).get("version"),
        cov.get("elements", 0), cov.get("checks", 0), cov.get("verified_checks", 0), cov.get("pass", 0),
        cov.get("fail", 0), cov.get("unknown", 0) + cov.get("out_of_scope", 0),
        "完整" if cov.get("visual_evidence_complete", True) else "缺失",
        "已声明" if cov.get("device_complete", True) else "未声明",
        ("已完整核对，存在差异" if cov.get("fail") else "已完整核对，无差异") if cov.get("complete") else "有未验收范围",
    )])
    coverage.append(["说明", safe_cell("通过和未验收范围按检查项统计；截图或设备信息缺失时不能给出完整验收结论；检查项覆盖不等于整页还原度。"), *([""] * 10)])
    _add_table_style(coverage)
    coverage.column_dimensions["A"].width = 20
    coverage.column_dimensions["B"].width = 32
    for column in range(3, 13):
        coverage.column_dimensions[get_column_letter(column)].width = 18

    retest = workbook.create_sheet("遗留问题复验")
    retest.append(["问题ID", "对应元素", "属性", "复验结果"])
    for item in result.get("retest", []):
        if item.get("result") == "resolved":
            continue
        retest.append([safe_cell(item.get(key)) for key in ("id", "element", "property", "result")])
    _add_table_style(retest)
    for column in range(1, 5):
        retest.column_dimensions[get_column_letter(column)].width = 28

    info = workbook.create_sheet("验收信息")
    info.append(["项目", "内容"])
    for key, value in [
        ("用例", result.get("case")), ("状态", result.get("state")),
        ("设计版本", result.get("design", {}).get("version")),
        ("单位", "logical_px；映射按项目确认，不把截图像素直接当作代码单位"),
        ("警告", result.get("warnings", [])), ("运行条件", result.get("context", {})),
    ]:
        info.append([safe_cell(key), safe_cell(value)])
    _add_table_style(info)
    info.column_dimensions["A"].width = 24
    info.column_dimensions["B"].width = 100
    workbook.save(destination)
