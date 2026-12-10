from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from PIL import Image, ImageDraw
from openpyxl import Workbook
from openpyxl.drawing.image import Image as SheetImage
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .common import safe_name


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
        return f"{shown} 逻辑像素"
    return shown


def _human_issue_subject(finding):
    for value in (finding.get("element_path"), finding.get("element"), finding.get("name")):
        parts = _human_path_parts(value)
        readable = [part for part in parts
                    if part.lower() not in {"page", "screen", "root", "首页", "页面", "页面区域"}
                    and not part.startswith((".", "#", "["))
                    and not re.fullmatch(r"[A-Za-z0-9_.$:-]+", part)]
        if readable:
            return "/".join(readable[-2:])
    return "页面元素"


def _issue_location(result, finding):
    page = result.get("page_name") or result.get("page_title") or result.get("case") or "页面"
    state = result.get("state")
    if state and str(state).lower() not in {"default", "默认态", "默认状态"}:
        page = f"{page}/{state}"
    return f"{page}「{_human_issue_subject(finding)}」"


def _description(result, finding, evidence_path=None, *, not_rechecked=False):
    issue_id = finding.get("id", "未编号")
    prop = finding.get("property")
    prop_name = PROPERTY_LABELS.get(prop, "样式")
    location = _issue_location(result, finding)
    if not_rechecked:
        body = f"上一轮登记的{location}{prop_name}差异本轮未能复验，需按原设计和运行条件重新确认。"
    elif finding.get("_visual_pending"):
        body = f"{location}{prop_name}的属性复验已通过，但设计稿与本轮实际运行页面尚未完成人工视觉核对，暂不能确认为已修复。"
    elif finding.get("status") != "confirmed":
        body = f"{location}{prop_name}差异待确认。对应元素或设计依据尚未确认。"
        if finding.get("expected") is not None or finding.get("actual") is not None:
            expected = _measured(prop, finding.get("expected"))
            actual = _measured(prop, finding.get("actual"))
            body += f"设计要求{expected}，实际采集{actual}。"
    elif prop == "text":
        body = f"{location}文案内容与设计稿不一致。"
    elif prop == "presence" and finding.get("actual") is False:
        body = f"缺少设计稿要求的{location}。"
    else:
        expected = _measured(prop, finding.get("expected"))
        actual = _measured(prop, finding.get("actual"))
        body = f"{location}{prop_name}不一致：设计为{expected}，实际为{actual}"
        if finding.get("delta") is not None:
            body += f"，相差{_measured(prop, finding['delta'])}"
        body += "。"
    if finding.get("_not_rechecked"):
        evidence = finding.get("_evidence_path")
    else:
        evidence = evidence_path or finding.get("evidence")
    source = f"截图：{evidence}" if evidence else "截图未采集"
    return f"[{issue_id}] {body}{source}。"


def device_category(result):
    environment = result.get("context", {}).get("environment", {})
    device = environment.get("device")
    platform = str(result.get("actual", {}).get("platform") or "未声明").lower()
    candidates = [str(device or "").lower(), platform]
    if device:
        candidates.insert(0, str(device).upper())
    if any(value in {"ios", "iphone", "ios phone"} or "iphone" in value for value in candidates):
        return "IOS"
    if any(value in {"ipad", "pad", "tablet"} or "ipad" in value for value in candidates):
        return "PAD"
    if any(value in {"android", "安卓"} or "android" in value or "pixel" in value for value in candidates):
        return "安卓"
    if any(value in {"harmony", "harmonyos", "鸿蒙"} or "harmony" in value for value in candidates):
        return "鸿蒙"
    if any(value in {"pc", "desktop"} for value in candidates):
        return "PC"
    if device and str(device).lower() != "unspecified":
        if str(device).upper() in {"IOS", "安卓", "鸿蒙", "PAD", "PC"}:
            return str(device).upper()
    return "设备未声明"


def _status(finding):
    if finding.get("_visual_pending"):
        return "待确认"
    status = finding.get("workflow_status")
    if status in STATUSES:
        return status
    return "待修复" if finding.get("status") == "confirmed" else "待确认"


def _page_name(result):
    return result.get("page_name") or result.get("page_title") or "首页"


def _human_path_parts(value):
    if not isinstance(value, str):
        return []
    return [part.strip() for part in re.split(r"[/／>›]+", value) if part.strip()]


def _human_repair_subject(finding):
    parts = _human_path_parts(finding.get("element_path") or finding.get("element"))
    readable = [part for part in parts
                if part not in {"首页", "页面", "页面区域"}
                and not part.startswith((".", "#"))
                and not re.fullmatch(r"[A-Za-z0-9_.$:-]+", part)]
    if not readable:
        return "页面区域", "页面区域"
    module = readable[0]
    if module == "通用卡片":
        module = readable[1] if len(readable) > 1 else "卡片内容"
    details = readable[:2]
    subject = "中的".join(details)
    return module, subject


def _human_repair_value(prop, value):
    if value is None:
        return "未读取"
    if prop in LOGICAL_PIXEL_PROPERTIES and isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"{text(value)} 像素"
    return text(value)


def _repair_description(issue_id, finding, check, retest_result):
    prop = finding.get("property")
    prop_name = PROPERTY_LABELS.get(prop, "显示内容")
    _, subject = _human_repair_subject(finding)
    expected = _human_repair_value(prop, check.get("expected"))
    before = _human_repair_value(prop, finding.get("actual"))
    after = _human_repair_value(prop, check.get("actual"))
    if retest_result == "resolved":
        return (f"{subject}：{prop_name}与设计稿不一致。设计要求：{expected}；修复前：{before}；"
                f"修复后：{after}。对应属性自动复验通过，仍待最终视觉对照。问题编号：{issue_id}。")
    return (f"{subject}：{prop_name}需要复验。设计要求：{expected}；修复前：{before}；"
            f"当前采集：{after}。本轮未能确认修复结果。问题编号：{issue_id}。")


def _add_picture(sheet, path, cell_ref, max_width, max_height=None):
    """Embed a verified local PNG at a visible size and return pixel dimensions."""
    if not path or not Path(path).is_file():
        return None
    try:
        with Image.open(path) as source:
            source.verify()
        with Image.open(path) as source:
            width, height = source.size
            if width <= 0 or height <= 0:
                return None
    except (OSError, ValueError):
        return None
    scale = min(max_width / width, max_height / height if max_height else 1, 1)
    image = SheetImage(str(path))
    image.width = max(1, round(width * scale))
    image.height = max(1, round(height * scale))
    sheet.add_image(image, cell_ref)
    return image.width, image.height


def evidence(design_image, actual_image, finding, destination, *, highlight=True):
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
        if index == 1 and highlight:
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


def _repair_rows(result, previous_session, design_image, actual_image, actual_snapshot, evidence_dir):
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
        before_path = after_path = runtime_after_path = None
        old_viewport = history.get(issue_id, {}).get("context", {}).get("viewport")
        if old_actual_image.is_file() and old.get("actual_bbox"):
            before_path = _crop_actual(old_actual_image, old["actual_bbox"], old_viewport,
                                       evidence_dir / f"{issue_id}-before.png")
        if actual_image and runtime and runtime.get("bbox"):
            runtime_after_path = _crop_actual(actual_image, runtime["bbox"], actual_snapshot.get("viewport"),
                                              evidence_dir / f"{issue_id}-after-runtime.png")
        if design_image and actual_image and runtime and runtime.get("bbox") and old.get("design_bbox"):
            comparison = dict(old, actual_bbox=runtime["bbox"])
            after_path = evidence(design_image, actual_image, comparison,
                                  evidence_dir / f"{issue_id}-after-comparison.png", highlight=False)
        element_checks = [item for item in result.get("checks", [])
                          if item.get("design_id") == old.get("design_id")]
        element_checks_pass = bool(element_checks) and all(
            item.get("result") == "pass" and item.get("mapping_confirmed") and item.get("basis_complete")
            for item in element_checks
        )
        note_parts = []
        if before_path is None:
            note_parts.append("缺少修复前局部截图证据")
        if after_path is None:
            note_parts.append("缺少设计稿与修复后实际运行的并排对照图")
        if runtime_after_path is None:
            note_parts.append("缺少修复后实际运行页面局部截图")
        if not element_checks_pass:
            note_parts.append("该元素仍有未通过、未映射或未读取的检查项")
        if before_path is None or after_path is None or runtime_after_path is None:
            note_parts.append("前后局部图片未完整生成")
        old_full_page_image = previous_session / "actual-full-page.png"
        if not old_full_page_image.is_file():
            note_parts.append("缺少修复前完整页面截图")
        machine_resolved = retest.get("result") == "resolved"
        description = _repair_description(issue_id, old, check, "resolved" if machine_resolved else "pending")
        module, _ = _human_repair_subject(old)
        position = f"{_page_name(result)}-{module}"
        if old.get("source_hint"):
            note_parts.append(f"研发代码定位：{old['source_hint']}")
        note_parts.append("属性复验通过；须人工逐项对照设计稿和本轮实际运行图")
        rows.append({"id": issue_id, "position": position, "before": before_path, "after": after_path,
                     "actual_after": runtime_after_path, "description": description,
                     "status": "待确认", "machine_resolved": machine_resolved,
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
    repairs = _repair_rows(result, previous_session, design_image, actual_image, actual_snapshot or {}, evidence_dir) if xlsx else []
    visual_pending = []
    history = {entry.get("finding", {}).get("id"): entry.get("finding", {})
               for entry in result.get("issue_history", [])}
    existing_ids = {finding.get("id") for finding in result["findings"]}
    for repair in repairs:
        if repair.get("status") != "待确认" or repair.get("id") in existing_ids:
            continue
        pending = dict(history.get(repair["id"], {}))
        if not pending:
            continue
        pending["status"] = "candidate"
        pending["workflow_status"] = "待确认"
        pending["_visual_pending"] = True
        pending["note"] = repair.get("note", "")
        pending["evidence"] = str(Path(repair["after"]).relative_to(session)) if repair.get("after") else None
        result["findings"].append(pending)
        existing_ids.add(repair["id"])
        visual_pending.append(repair["id"])
        if repair.get("after"):
            images[repair["id"]] = repair["after"]
    result["visual_review_pending"] = visual_pending
    if visual_pending:
        result["coverage"]["complete"] = False
        result["coverage"]["visual_repair_review_complete"] = False
        result["warnings"].append("自动属性复验通过的修复项尚未完成设计稿视觉核对；已转入 UI 验收表待确认")
    else:
        result["coverage"]["visual_repair_review_complete"] = True
    (session / "review.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (session / "suggested-mappings.json").write_text(json.dumps(result["suggested_mappings"], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if xlsx:
        write_xlsx(result, session / "issues.xlsx", images, previous_session=previous_session)
        before_page = Path(previous_session) / "actual-full-page.png" if previous_session else None
        completed_repairs = [repair for repair in repairs
                             if repair.get("status") == "已修复" and repair.get("visual_review_result") == "matched"]
        write_repair_xlsx(result, session / "已修复问题记录.xlsx", completed_repairs,
                          before_page_image=before_page if completed_repairs and before_page and before_page.is_file() else None)


def _add_table_style(sheet, header_color="263746"):
    header_fill = PatternFill("solid", fgColor=header_color)
    header_font = Font(name="Arial Unicode MS", color="FFFFFF", bold=True)
    thin_gray = Side(style="thin", color="D5DCE2")
    for cell in sheet[1]:
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = Border(bottom=thin_gray)
    sheet.row_dimensions[1].height = 30
    for row in sheet.iter_rows(min_row=2):
        for cell in row:
            cell.font = Font(name="Arial Unicode MS", size=10)
            cell.alignment = Alignment(vertical="center", wrap_text=True)
            cell.border = Border(bottom=thin_gray)
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions


def _acceptance_findings(result, previous_session, evidence_dir, images):
    findings = list(result.get("findings", []))
    seen = {finding.get("id") for finding in findings}
    history = {entry.get("finding", {}).get("id"): entry
               for entry in result.get("issue_history", [])}
    for retest in result.get("retest", []):
        issue_id = retest.get("id")
        if retest.get("result") == "resolved" or not issue_id or issue_id in seen:
            continue
        old = history.get(issue_id, {}).get("finding")
        if not old:
            continue
        carried = dict(old)
        carried["_not_rechecked"] = True
        findings.append(carried)
        seen.add(issue_id)
        source = Path(previous_session) if previous_session else None
        evidence = old.get("evidence")
        if source and evidence:
            source_image = source / evidence
            if source_image.is_file():
                destination = evidence_dir / f"{safe_name(issue_id)}-previous{source_image.suffix.lower()}"
                shutil.copy2(source_image, destination)
                images[issue_id] = destination
                carried["_evidence_path"] = str(destination.relative_to(evidence_dir.parent))
    return findings


def _conclusion_text(result, findings):
    coverage = result.get("coverage", {})
    complete = (coverage.get("complete", False)
                and coverage.get("visual_evidence_complete", True)
                and coverage.get("device_complete", True))
    if findings:
        message = f"本轮登记 {len(findings)} 项未解决或待确认问题。"
    elif complete:
        message = f"已核对 {coverage.get('checks', 0)} 项设计属性，未发现已确认问题。"
    else:
        message = "未发现已确认问题，但本轮验收尚未完成。"
    reasons = []
    unverified = max(0, coverage.get("checks", 0) - coverage.get("verified_checks", 0)) + coverage.get("out_of_scope", 0)
    if unverified:
        reasons.append(f"{unverified} 项检查未验收")
    if coverage.get("visual_evidence_complete") is False:
        reasons.append("页面截图证据不完整")
    if coverage.get("device_complete") is False:
        reasons.append("目标设备信息缺失")
    if coverage.get("visual_repair_review_complete") is False:
        reasons.append("修复项尚未完成人工视觉核对")
    if not complete and not reasons:
        reasons.append("验收覆盖尚未完成")
    if reasons and not findings:
        message += "未验收范围：" + "，".join(reasons) + "。"
    elif reasons:
        message += "另有" + "，".join(reasons) + "。"
    return message


def write_repair_xlsx(result, destination, repairs, before_page_image=None):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "已修复问题记录"
    sheet.sheet_view.showGridLines = False
    sheet.append(["位置", "修复前", "修复后", "问题描述", "修复状态", "备注"])
    seen = set()
    unique_repairs = []
    for repair in repairs:
        if repair.get("status") != "已修复" or repair.get("visual_review_result") != "matched":
            continue
        issue_id = repair.get("id")
        if not issue_id or issue_id in seen:
            continue
        seen.add(issue_id)
        unique_repairs.append(repair)
    for row_index, repair in enumerate(unique_repairs, 2):
        sheet.append([safe_cell(repair.get("position")), "修复前实际局部图",
                      "修复后对照图：左为设计稿，右为实际运行", safe_cell(repair.get("description")),
                      safe_cell(repair.get("status") or "待验证"), safe_cell(repair.get("note", ""))])
        for column, key in ((2, "before"), (3, "after")):
            path = repair.get(key)
            dimensions = _add_picture(sheet, path, f"{get_column_letter(column)}{row_index}", 180, 130)
            if dimensions:
                sheet.row_dimensions[row_index].height = max(sheet.row_dimensions[row_index].height or 15,
                                                             round(dimensions[1] * 0.75 + 12))
            elif not path:
                sheet.cell(row_index, column, "缺少局部截图证据")
            else:
                sheet.cell(row_index, column, "局部截图文件无法读取")
        sheet.row_dimensions[row_index].height = max(sheet.row_dimensions[row_index].height or 15, 92)
    _add_table_style(sheet, header_color="4E4B86")
    conclusion_row = sheet.max_row + 1
    sheet.cell(conclusion_row, 1, "修复结论")
    if unique_repairs:
        conclusion = f"本轮已完成并通过视觉复验的修复共 {len(unique_repairs)} 项。"
    else:
        conclusion = "本轮已完成并通过视觉复验的修复共 0 项。未确认项请查看 UI 验收记录。"
    sheet.cell(conclusion_row, 3, safe_cell(conclusion))
    for cell in sheet[conclusion_row]:
        cell.fill = PatternFill("solid", fgColor="F0F2FA")
        cell.font = Font(name="Arial Unicode MS", size=10, bold=cell.column == 1, color="263746")
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        cell.border = Border(bottom=Side(style="thin", color="D5DCE2"))
    sheet.row_dimensions[conclusion_row].height = 34
    for column, width in {"A": 28, "B": 30, "C": 30, "D": 58, "E": 15, "F": 32}.items():
        sheet.column_dimensions[column].width = width
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    sheet.print_title_rows = "1:1"
    sheet.print_area = f"A1:F{conclusion_row}"

    if unique_repairs:
        full_page = workbook.create_sheet("修复前完整页面", 1)
        full_page.sheet_view.showGridLines = False
        full_page.sheet_view.zoomScale = 75
        full_page["A1"] = "修复前完整页面"
        full_page["A1"].font = Font(name="Arial Unicode MS", bold=True, size=16, color="263746")
        full_page["A2"] = "页面"
        full_page["B2"] = safe_cell(_page_name(result))
        full_page["A3"] = "状态"
        full_page["B3"] = safe_cell(result.get("state") or "未注明")
        full_page.column_dimensions["A"].width = 16
        full_page.column_dimensions["B"].width = 32
        full_page.sheet_properties.pageSetUpPr.fitToPage = True
        full_page.page_setup.fitToWidth = 1
        full_page.page_setup.fitToHeight = 1
        if before_page_image and Path(before_page_image).is_file():
            dimensions = _add_picture(full_page, before_page_image, "A5", 900)
            if dimensions:
                full_page["A4"] = "修复前页面截图"
                full_page["A4"].font = Font(name="Arial Unicode MS", bold=True, size=10)
        else:
            full_page["A4"] = "缺少修复前完整页面截图证据"
            full_page["A4"].font = Font(name="Arial Unicode MS", color="C00000", bold=True, size=10)
        for cell_ref in ("A2", "B2", "A3", "B3"):
            full_page[cell_ref].font = Font(name="Arial Unicode MS", size=10, bold=cell_ref.startswith("A"))

    summary = workbook.create_sheet("修复统计")
    summary.append(["统计项", "数量/说明"])
    summary.append(["已登记修复项数", '=COUNTIF(\'已修复问题记录\'!E2:E1048576,"已修复")'])
    summary.append(["已修复项数", '=COUNTIF(\'已修复问题记录\'!E2:E1048576,"已修复")'])
    summary.append(["完成视觉核验并已修复数", len(unique_repairs)])
    summary.append(["页面/状态", safe_cell(f"{result.get('case')} / {result.get('state')}")])
    summary.append(["统计说明", "自动属性复验通过不代表已修复。只有核对设计稿与修复后实际运行图并确认吻合后才能标记已修复。"])
    _add_table_style(summary)
    summary.column_dimensions["A"].width = 28
    summary.column_dimensions["B"].width = 96
    workbook.calculation.fullCalcOnLoad = True
    workbook.calculation.forceFullCalc = True
    workbook.calculation.calcMode = "auto"
    workbook.save(destination)


def write_xlsx(result, destination, images, previous_session=None):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "验收记录"
    sheet.append(VISIBLE_HEADERS)
    sheet.sheet_view.showGridLines = False
    device = device_category(result)
    evidence_dir = Path(destination).parent / "evidence"
    findings = _acceptance_findings(result, previous_session, evidence_dir, images)
    for row_index, finding in enumerate(findings, 2):
        issue_id = finding["id"]
        image_path = images.get(issue_id)
        image_ref = finding.get("_evidence_path") or finding.get("evidence")
        description = _description(result, finding, image_ref,
                                   not_rechecked=finding.get("_not_rechecked", False))
        priority = finding.get("priority")
        if priority not in PRIORITIES:
            priority = "待评估"
        row_device = device
        if finding.get("_not_rechecked"):
            record = next((entry for entry in result.get("issue_history", [])
                           if entry.get("finding", {}).get("id") == issue_id), {})
            old_context = record.get("context", {})
            row_device = device_category({"context": old_context,
                                         "actual": {"platform": old_context.get("platform")}})
        row = [row_device, "", safe_cell(description), priority,
               "待确认" if finding.get("_not_rechecked") else _status(finding), finding.get("note", "")]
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
    header_fill = PatternFill("solid", fgColor="A8B5FF")
    header_font = Font(name="Arial Unicode MS", color="FFFFFF", bold=True)
    thin_gray = Side(style="thin", color="C9CBD4")
    for cell in sheet[1]:
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = Border(bottom=thin_gray)
    sheet.row_dimensions[1].height = 30
    for row in sheet.iter_rows(min_row=2, max_row=1 + len(findings), max_col=6):
        for cell in row:
            cell.font = Font(name="Arial Unicode MS", size=10)
            cell.alignment = Alignment(vertical="center", wrap_text=True,
                                       horizontal="center" if cell.column in (1, 4, 5) else "left")
            cell.border = Border(bottom=thin_gray)
    for row_index in range(2, 2 + len(findings)):
        sheet.row_dimensions[row_index].height = max(sheet.row_dimensions[row_index].height or 15, 78)
    sheet.column_dimensions["A"].width = 16
    sheet.column_dimensions["B"].width = 32
    sheet.column_dimensions["C"].width = 58
    sheet.column_dimensions["D"].width = 13
    sheet.column_dimensions["E"].width = 15
    sheet.column_dimensions["F"].width = 32
    sheet.freeze_panes = "A2"
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    sheet.auto_filter.ref = f"A1:F{max(sheet.max_row, 1)}"
    priorities = DataValidation(type="list", formula1='"' + ",".join(PRIORITIES) + '"', allow_blank=True)
    statuses = DataValidation(type="list", formula1='"' + ",".join(STATUSES) + '"', allow_blank=True)
    sheet.add_data_validation(priorities)
    sheet.add_data_validation(statuses)
    if findings:
        priorities.add(f"D2:D{len(findings) + 1}")
        statuses.add(f"E2:E{len(findings) + 1}")
    conclusion_row = len(findings) + 3
    sheet.cell(conclusion_row, 1, "验收结论")
    sheet.cell(conclusion_row, 3, safe_cell(_conclusion_text(result, findings)))
    for cell in (sheet.cell(conclusion_row, 1), sheet.cell(conclusion_row, 3)):
        cell.font = Font(name="Arial Unicode MS", size=10, bold=cell.column == 1, color="263746")
        cell.fill = PatternFill("solid", fgColor="F0F2FA")
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    sheet.row_dimensions[conclusion_row].height = 32
    sheet.auto_filter.ref = f"A1:F{len(findings) + 1}"
    workbook.save(destination)
