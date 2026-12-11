#!/usr/bin/env python3
"""Single installed entry point: prepare, snapshot, compare, record, repair, report."""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import workflow as flow


def refresh(data, output):
    flow.prepare(data)
    for phase in ("implementation", "final"):
        for review in data[phase]["reviews"]:
            for index, item in enumerate(review["nodes"]):
                if not item.get("comparison"):
                    continue
                errors = []
                # Implementation is retained as historical phase evidence;
                # final evidence alone may describe the current product.
                flow.read_comparison(data, output, item["comparison"], errors, current=phase == "final")
                if errors:
                    review["nodes"][index] = {"node_id": item["node_id"], "checks": {
                        check: {"result": "unverified", "reason": "源码/条件变化，需重新运行对照"}
                        for check in sorted(flow.REVIEW_CHECKS)}}
            if review.get("page_comparison"):
                errors = []
                flow.read_comparison(data, output, review["page_comparison"], errors, current=True)
                if errors:
                    review.pop("page_comparison")
                    review.pop("page_pixel_explanation", None)


def _picture(sheet, path, cell, max_width=320):
    from openpyxl.drawing.image import Image
    picture = Image(str(path))
    scale = min(max_width / picture.width, 160 / picture.height, 1)
    picture.width *= scale
    picture.height *= scale
    sheet.add_image(picture, cell)


def generate_reports(data, output):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    assessment = flow.assess(data, output, "final")
    if assessment["errors"]:
        raise ValueError("\n".join(assessment["errors"]))
    destination = output / "reports"
    destination.mkdir(parents=True, exist_ok=True)
    tables = (("issues.xlsx", "验收记录", ["设备", "截图", "问题描述", "优先级", "验收状态", "备注"], assessment["issues"]),
              ("已修复问题记录.xlsx", "已修复问题记录", ["位置", "修复前", "修复后", "问题描述", "修复状态", "备注"], assessment["repairs"]))
    files = {}
    for filename, title, headers, items in tables:
        book = Workbook()
        sheet = book.active
        sheet.title = title
        sheet.append(headers)
        sheet.freeze_panes = "A2"
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="263746")
        for index, item in enumerate(items, 2):
            annotation = data.get("annotations", {}).get(item["id"], {})
            note = annotation.get("note", "")
            if filename == "issues.xlsx":
                sheet.append([item["device"], "对应设计与实际局部图", f"[{item['id']}] {item['location']}：{item['reason']}",
                              annotation.get("priority", item["priority"]), item["status"],
                              "；".join(item["reasons"] + ([note] if note else []))])
                _picture(sheet, output / item["screenshot"], f"B{index}")
            else:
                before = output / Path(item["before_comparison"]).parent / "actual.png"
                sheet.append([item["location"], "修复前实际局部图", "设计与修复后实际局部图",
                              f"[{item['id']}] {item['reason']}；源码变更、同条件逐项对照与基线回归已核验。", "已修复", note])
                _picture(sheet, before, f"B{index}")
                _picture(sheet, output / item["screenshot"], f"C{index}")
            sheet.row_dimensions[index].height = 132
        row = len(items) + 2
        if filename == "issues.xlsx":
            conclusion = f"验收结论：遗留/待确认 {len(items)} 项；最终未验收节点 {len(assessment['coverage'])} 项、全页状态 {len(assessment['page_coverage'])} 项；实现阶段缺项 {len(assessment['process_coverage'])} 项。"
        else:
            conclusion = f"修复结论：已修复 {len(items)} 项；未完成和待确认内容见 UI 验收表；未验收范围见验收结论。"
        sheet.cell(row, 1, conclusion)
        sheet.merge_cells(start_row=row, start_column=1, end_row=row, end_column=6)
        sheet.row_dimensions[row].height = 36
        for gap in assessment["coverage"] + assessment["page_coverage"] + assessment["process_coverage"]:
            row += 1
            sheet.cell(row, 1, f"未验收：{gap['target_id']} / {gap['state_id']} / {gap['node_id']}；{gap['reason']}")
            sheet.merge_cells(start_row=row, start_column=1, end_row=row, end_column=6)
        if not items:
            # An honest zero-item report still shows available design/runtime evidence.
            comparisons = [review.get("page_comparison") for review in data["final"]["reviews"]]
            comparisons += [node.get("comparison") for review in data["final"]["reviews"] for node in review["nodes"]]
            reference = next((ref for ref in comparisons if ref), None)
            row += 1
            sheet.cell(row, 1, "页面对照样例（不计为问题或修复项）" if reference else "截图未采集，相关范围未验收")
            if reference:
                _picture(sheet, output / Path(reference).parent / "pair.png", f"B{row}", 640)
                sheet.row_dimensions[row].height = 140
        widths = [24, 47, 47, 50, 18, 52]
        if filename == "issues.xlsx":
            widths = [14, 55, 64, 16, 18, 64]
        for column, width in enumerate(widths, 1):
            sheet.column_dimensions[get_column_letter(column)].width = width
        for cells in sheet:
            for cell in cells:
                if isinstance(cell.value, str) and cell.value.startswith(("=", "+", "-", "@")):
                    cell.data_type = "s"
                cell.alignment = Alignment(vertical="top", wrap_text=True)
        path = destination / filename
        book.save(path)
        files[filename] = flow.sha(path.read_bytes())
    flow.write_json(destination / "assessment.json", assessment)
    flow.write_json(destination / "manifest.json", {
        "schema_version": flow.VERSION, "tool_sha256": flow.tool_digest(),
        "input_sha256": flow.sha(flow.canonical(data)),
        "assessment_sha256": flow.sha(flow.canonical(assessment)), "files": files})
    return assessment


def main(argv=None):
    parser = argparse.ArgumentParser(description="UI 逐项对照与双表交付")
    parser.add_argument("--checklist", required=True, type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("prepare", help="默认全部未验收；失效的运行证据重置为未验收，保留差异历史")
    commands.add_parser("snapshot", help="在改产品代码前留存不可覆盖的源码快照")
    comparison = commands.add_parser("compare", help="同尺寸双图、像素候选和源码绑定；不会自动判一致")
    for name in ("target", "state", "node", "design", "actual"):
        comparison.add_argument("--" + name, required=True)
    comparison.add_argument("--source-snapshot", help="仅对真实历史采集证据使用对应历史源码快照")
    comparison.add_argument("--page-role", choices=("baseline", "final"), help="--node @page 时绑定全页基线/最终回归")
    comparison.add_argument("--pixel-explanation", default="", help="最终全页像素候选在实际逐项核对后的说明")
    record = commands.add_parser("record", help="实际看图后逐项记录，发现差异即自动入账")
    for name in ("target", "state", "node", "comparison"):
        record.add_argument("--" + name, required=True)
    record.add_argument("--phase", required=True, choices=("implementation", "final"))
    record.add_argument("--checks", required=True, type=Path, help="九类检查结果 JSON，不接受整体 matched/resolved")
    record.add_argument("--pixel-explanation", default="", help="像素候选经逐项核对后的具体结论；无法说明则保持未验收")
    repair = commands.add_parser("repair", help="登记修复复验请求；状态由源码变化和最终对照计算")
    repair.add_argument("--issue", required=True)
    repair.add_argument("--baseline", required=True, help="原始基线的节点对照记录")
    commands.add_parser("report", help="统一生成两份带嵌图的 XLSX 与机器结论，不要求先宣称验收完成")
    args = parser.parse_args(argv)
    try:
        checklist = args.checklist.resolve()
        output = checklist.parent
        data = flow.read_json(checklist)
        if data.get("schema_version") != flow.VERSION:
            raise ValueError("请使用 schema_version 4 清单；旧结论不自动迁移为通过")
        if args.command == "prepare":
            refresh(data, output)
        elif args.command == "snapshot":
            print(flow.snapshot_sources(data, output))
        elif args.command == "compare":
            reference = flow.compare(data, output, args.target, args.state, args.node,
                                     args.design, args.actual, args.source_snapshot)
            if args.page_role:
                if args.node != "@page":
                    raise ValueError("全页回归角色只允许 --node @page")
                if args.page_role == "baseline":
                    target = next(target for target in data["targets"] if target["id"] == args.target)
                    existing = target.setdefault("baseline_pages", {}).get(args.state)
                    if existing and existing != reference:
                        raise ValueError("原始全页基线已绑定，不可用后续页面替换")
                    target["baseline_pages"][args.state] = reference
                else:
                    flow.prepare(data)
                    review = next(item for item in data["final"]["reviews"] if (item["target_id"], item["state_id"]) == (args.target, args.state))
                    review["page_comparison"] = reference
                    review["page_pixel_explanation"] = args.pixel_explanation
            print(reference)
        elif args.command == "record":
            flow.record_checks(data, output, args.phase, args.target, args.state, args.node,
                               args.comparison, flow.read_json(args.checks), args.pixel_explanation)
        elif args.command == "repair":
            findings = flow._findings(data, output, {}, errors := [])
            if errors or args.issue not in findings:
                raise ValueError("未找到有效的已登记问题：" + "; ".join(errors))
            repairs = data.setdefault("repairs", [])
            if any(item["issue_id"] == args.issue for item in repairs):
                raise ValueError("该修复请求已登记；补证请更新对应原始证据引用")
            repairs.append({"issue_id": args.issue, "before_comparison": findings[args.issue]["before_comparison"],
                            "baseline_comparison": args.baseline})
        else:
            assessment = generate_reports(data, output)
            print(f"已生成双表：修复 {len(assessment['repairs'])} 项，遗留/待确认 {len(assessment['issues'])} 项，未验收节点 {len(assessment['coverage'])} 项，全页状态 {len(assessment['page_coverage'])} 项。")
        if args.command != "report":
            flow.write_json(checklist, data)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        parser.exit(2, f"执行失败：{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
