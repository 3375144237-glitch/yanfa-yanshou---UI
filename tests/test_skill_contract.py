import copy
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from openpyxl import load_workbook
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / ".agents/skills/ui-implementation/tools"
sys.path.insert(0, str(TOOLS))
import workflow as FLOW
from run_ui import generate_reports, refresh
from check_run import main as gate_main


class SkillContractTests(unittest.TestCase):
    def setUp(self):
        cache = ROOT / ".cache"
        cache.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=cache)
        self.base = Path(self.temp.name)
        self.project = self.base / "project"
        self.output = self.project / "outputs" / "run"
        self.output.mkdir(parents=True)
        (self.project / "src").mkdir()
        (self.project / "src/page.tsx").write_text("export const x = 0;\n", encoding="utf-8")
        self.data = {
            "schema_version": 4, "project_root": "../..",
            "design": {
                "figma_url": "https://figma.example/file/synthetic", "page": "Synthetic",
                "version": "v1", "units": "CSS px",
                "instructions": {key: "empty" for key in ("comments", "annotations", "measurements")},
                "instruction_notes": {}, "node_count": 1,
                "node_snapshot": "design-node-snapshot.json", "export_manifest": "exports.json",
                "inventory": [{
                    "id": "title-node", "parent_id": None, "name": "Title", "kind": "TEXT",
                    "visibility_status": "read", "visible": True, "design_status": "read",
                    "bbox": {"x": 0, "y": 0, "width": 80, "height": 40},
                    "layout": {"mode": "fixed"}, "layout_status": "read",
                    "export_status": "read", "export_settings": [],
                    "rendering": {"mode": "code", "code_refs": [{"file": "src/page.tsx", "locator": ".title"}]},
                }],
            },
            "pages": [{"id": "p1", "name": "Synthetic page", "node_ids": ["title-node"]}],
            "targets": [{"id": "desktop", "page_id": "p1", "platform": "Web", "device": "PC",
                         "viewport": "80x40", "runtime": "Synthetic test runtime", "data_id": "fixture-v1",
                         "states": [{"id": "default", "name": "Default"}]}],
            "modules": [{"id": "heading", "page_id": "p1", "name": "Heading",
                         "design_node_ids": ["title-node"], "source_files": ["src/page.tsx"]}],
            "components": [], "implementation": {"reviews": []}, "final": {"reviews": []},
            "repairs": [], "annotations": {},
        }
        self.save_design()
        FLOW.write_json(self.output / "exports.json", {"exports": []})
        self.image("design.png")
        self.image("actual.png")
        FLOW.prepare(self.data)

    def tearDown(self):
        self.temp.cleanup()

    def image(self, name, color="white"):
        Image.new("RGB", (80, 40), color).save(self.output / name)
        return name

    def save_design(self):
        design = self.data["design"]
        design["node_count"] = len(design["inventory"])
        FLOW.write_json(self.output / "design-node-snapshot.json", {
            "figma_url": design["figma_url"], "page": design["page"], "node_count": design["node_count"],
            "nodes": [{key: value for key, value in node.items() if key != "rendering"} for node in design["inventory"]]})

    def compare(self, node="title-node", target="desktop", state="default", actual="actual.png"):
        return FLOW.compare(self.data, self.output, target, state, node, "design.png", actual)

    def checks(self, difference=None):
        checks = {key: {"result": "matched"} for key in sorted(FLOW.REVIEW_CHECKS)}
        if difference:
            checks[difference] = {"result": "different", "reason": "Synthetic visible offset", "priority": "P1"}
        return checks

    def record(self, comparison, phase="final", difference=None, node="title-node", target="desktop", explanation=""):
        FLOW.record_checks(self.data, self.output, phase, target, "default", node,
                           comparison, self.checks(difference), explanation)
        if phase == "final":
            previous = next(item for item in self.data["implementation"]["reviews"] if item["target_id"] == target)
            original = next(item for item in previous["nodes"] if item["node_id"] == node)
            if not original.get("comparison"):
                FLOW.record_checks(self.data, self.output, "implementation", target, "default", node,
                                   comparison, self.checks(difference), explanation)
            page = FLOW.compare(self.data, self.output, target, "default", "@page", "design.png", "actual.png")
            review = next(item for item in self.data["final"]["reviews"] if item["target_id"] == target)
            review["page_comparison"] = page

    def assess(self, stage="final"):
        return FLOW.assess(self.data, self.output, stage)

    def repair_setup(self, baseline_color="gray", before_color="gray", after_color="white", change_source=True):
        self.image("baseline.png", baseline_color)
        self.image("before.png", before_color)
        baseline = self.compare(actual="baseline.png")
        before = self.compare(actual="before.png")
        self.record(before, phase="implementation", difference="geometry", explanation="Synthetic known difference")
        page_before = FLOW.compare(self.data, self.output, "desktop", "default", "@page", "design.png", "baseline.png")
        self.data["targets"][0]["baseline_pages"] = {"default": page_before}
        if change_source:
            (self.project / "src/page.tsx").write_text("export const x = 1;\n", encoding="utf-8")
        self.image("after.png", after_color)
        after = self.compare(actual="after.png")
        self.record(after, explanation="Synthetic explicit review of pixel candidate")
        final_page = FLOW.compare(self.data, self.output, "desktop", "default", "@page", "design.png", "after.png")
        self.data["final"]["reviews"][0]["page_comparison"] = final_page
        self.data["final"]["reviews"][0]["page_pixel_explanation"] = "Synthetic explicit full-page review"
        iid = FLOW.issue_id("desktop", "default", "title-node", "geometry")
        self.data["repairs"] = [{"issue_id": iid, "before_comparison": before, "baseline_comparison": baseline}]
        return before, after, iid

    def test_prepare_defaults_to_unverified_and_cannot_pass_completion(self):
        result = self.assess()
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["counts"], {"matched": 0, "different": 0, "unverified": 1})
        self.assertFalse(result["complete"])
        self.assertEqual(result["pages"][0]["status"], "unverified")
        self.assertEqual(result["modules"][0]["status"], "unverified")

    def test_legacy_checklist_is_rejected(self):
        for version in (1, 2, 3):
            self.data["schema_version"] = version
            self.assertIn("schema_version 4", self.assess()["errors"][0])

    def test_new_page_design_can_map_planned_files_but_runtime_cannot_skip_them(self):
        (self.project / "src/page.tsx").unlink()
        self.data["design"]["inventory"][0]["rendering"]["code_refs"][0]["planned"] = True
        self.assertEqual(self.assess("design")["errors"], [])
        self.assertTrue(any("文件不存在" in error for error in self.assess("implementation")["errors"]))

    def test_matched_requires_actual_design_comparison_and_method(self):
        item = self.data["final"]["reviews"][0]["nodes"][0]
        item["checks"] = self.checks()
        result = self.assess()
        self.assertTrue(any("设计、实际、并排证据" in error for error in result["errors"]))
        reference = self.compare()
        self.record(reference)
        self.assertTrue(self.assess()["complete"])

    def test_unlisted_visual_difference_is_a_candidate_and_stays_unverified(self):
        with Image.open(self.output / "actual.png") as image:
            ImageDraw.Draw(image).rectangle((60, 0, 79, 39), fill="cyan")
            image.save(self.output / "actual.png")
        reference = self.compare()
        # The image differs although the caller supplies no difference ID.
        self.record(reference)
        result = self.assess()
        self.assertEqual(result["errors"], [])
        self.assertGreater(result["counts"]["unverified"], 0)
        self.assertFalse(result["complete"])
        self.assertEqual(len(result["coverage"]), 1)

    def test_explicit_difference_is_automatically_in_ledger_and_embedded_in_report(self):
        self.image("actual.png", "red")
        reference = self.compare()
        self.record(reference, difference="geometry", explanation="Visible geometry mismatch")
        result = generate_reports(self.data, self.output)
        self.assertEqual(result["errors"], [])
        self.assertEqual(len(result["issues"]), 1)
        self.assertEqual(result["issues"][0]["status"], "待修复")
        book = load_workbook(self.output / "reports/issues.xlsx")
        self.assertEqual(book.sheetnames, ["验收记录"])
        self.assertEqual(book.active["E2"].value, "待修复")
        self.assertEqual(len(book.active._images), 1)
        self.assertEqual(FLOW.validate_reports(self.data, self.output, result), [])

    def test_missing_node_is_unverified_not_matched(self):
        self.data["final"]["reviews"][0]["nodes"] = []
        result = self.assess()
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["counts"]["unverified"], 1)

    def test_all_nodes_matched_cannot_hide_missing_final_page_evidence(self):
        self.record(self.compare())
        self.data["final"]["reviews"][0].pop("page_comparison")
        result = self.assess()
        self.assertEqual(result["counts"]["matched"], 1)
        self.assertEqual(len(result["page_coverage"]), 1)
        self.assertFalse(result["complete"])

    def test_final_cannot_skip_implementation_comparisons(self):
        self.record(self.compare())
        self.data["implementation"]["reviews"] = []
        result = self.assess()
        self.assertEqual(result["counts"]["matched"], 1)
        self.assertEqual(len(result["process_coverage"]), 1)
        self.assertFalse(result["complete"])

    def test_full_page_candidate_cannot_be_hidden_by_matching_node_crops(self):
        self.record(self.compare())
        self.image("different-page.png", "cyan")
        page = FLOW.compare(self.data, self.output, "desktop", "default", "@page", "design.png", "different-page.png")
        self.data["final"]["reviews"][0]["page_comparison"] = page
        result = self.assess()
        self.assertEqual(result["counts"]["matched"], 1)
        self.assertTrue(any("全页像素候选" in gap["reason"] for gap in result["page_coverage"]))
        self.assertFalse(result["complete"])

    def test_parent_cannot_be_declared_complete_while_child_is_unverified(self):
        for where in ("pages", "modules"):
            self.data[where][0]["status"] = "complete"
            result = self.assess()
            self.assertTrue(any("不得手填" in error for error in result["errors"]))
            self.data[where][0].pop("status")

    def test_diff_without_standard_finding_record_is_rejected(self):
        self.image("actual.png", "red")
        reference = self.compare()
        self.record(reference, difference="assets", explanation="Different asset")
        import shutil
        shutil.rmtree(self.output / "findings")
        result = self.assess()
        self.assertTrue(any("统一 record" in error for error in result["errors"]))

    def test_orphan_issue_image_and_json_are_not_silently_ignored(self):
        folder = self.output / "findings/orphan"
        folder.mkdir(parents=True)
        Image.new("RGB", (10, 10), "red").save(folder / "forgotten.png")
        result = self.assess()
        self.assertTrue(any("差异证据未登记" in error for error in result["errors"]))

    def test_past_difference_cannot_disappear_by_marking_final_matched(self):
        self.image("before.png", "red")
        before = self.compare(actual="before.png")
        self.record(before, phase="implementation", difference="geometry", explanation="Synthetic difference")
        self.record(self.compare())
        result = self.assess()
        self.assertEqual(len(result["issues"]), 1)
        self.assertEqual(result["issues"][0]["status"], "待确认")
        self.assertFalse(result["complete"])

    def test_repair_without_actual_product_source_change_stays_pending(self):
        self.repair_setup(change_source=False)
        result = generate_reports(self.data, self.output)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["repairs"], [])
        self.assertTrue(any("源码变更" in reason for reason in result["issues"][0]["reasons"]))
        repaired = load_workbook(self.output / "reports/已修复问题记录.xlsx")
        self.assertIn("0 项", repaired.active["A2"].value)
        self.assertGreaterEqual(len(repaired.active._images), 1)
        self.assertFalse(any(cell.value == "待确认" for row in repaired.active for cell in row))

    def test_repair_with_missing_baseline_stays_in_acceptance_document(self):
        self.repair_setup()
        self.data["repairs"][0].pop("baseline_comparison")
        result = generate_reports(self.data, self.output)
        self.assertEqual(result["errors"], [])
        self.assertEqual(len(result["repairs"]), 0)
        self.assertEqual(result["issues"][0]["status"], "待确认")

    def test_post_repair_worse_than_original_baseline_is_blocked(self):
        self.repair_setup(baseline_color=(240, 240, 240), before_color=(180, 180, 180), after_color=(220, 220, 220))
        result = self.assess()
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["repairs"], [])
        self.assertTrue(any("基线更差" in reason for reason in result["issues"][0]["reasons"]))

    def test_full_page_regression_is_checked_even_when_local_repair_improves(self):
        self.repair_setup()
        self.image("regressed.png", "black")
        current = FLOW.compare(self.data, self.output, "desktop", "default", "@page", "design.png", "regressed.png")
        self.data["final"]["reviews"][0]["page_comparison"] = current
        result = self.assess()
        self.assertEqual(result["repairs"], [])
        self.assertTrue(any("整页比原始基线更差" in reason for reason in result["issues"][0]["reasons"]))

    def test_cannot_use_post_repair_image_as_the_original_local_baseline(self):
        _, after, _ = self.repair_setup()
        self.data["repairs"][0]["baseline_comparison"] = after
        result = self.assess()
        self.assertEqual(result["repairs"], [])
        self.assertTrue(any("最初绑定" in reason for reason in result["issues"][0]["reasons"]))

    def test_real_source_change_with_matching_design_and_regression_passes(self):
        self.repair_setup()
        result = generate_reports(self.data, self.output)
        self.assertEqual(result["errors"], [])
        self.assertTrue(result["complete"])
        self.assertEqual(len(result["repairs"]), 1)
        self.assertEqual(result["issues"], [])
        self.assertEqual(FLOW.validate_reports(self.data, self.output, result), [])
        book = load_workbook(self.output / "reports/已修复问题记录.xlsx")
        self.assertEqual(book.active["E2"].value, "已修复")
        self.assertEqual(len(book.active._images), 2)

    def test_modified_or_placeholder_evidence_is_rejected(self):
        reference = self.compare()
        self.record(reference)
        (self.output / Path(reference).parent / "actual.png").write_bytes(b"fake screenshot")
        with self.assertRaises((OSError, ValueError)):
            self.assess()

    def test_resizing_to_hide_a_difference_is_rejected(self):
        Image.new("RGB", (40, 20), "white").save(self.output / "actual.png")
        with self.assertRaisesRegex(ValueError, "禁止拉伸"):
            self.compare()

    def test_final_record_becomes_stale_after_source_change_and_refresh_preserves_history(self):
        self.repair_setup()
        (self.project / "src/page.tsx").write_text("export const x = 2;\n")
        result = self.assess()
        self.assertTrue(any("必须重新采集" in error for error in result["errors"]))
        refresh(self.data, self.output)
        result = self.assess()
        self.assertEqual(result["errors"], [])
        self.assertGreater(result["counts"]["unverified"], 0)
        self.assertEqual(len(result["issues"]), 1)

    def test_project_local_workbook_cannot_replace_authoritative_report(self):
        self.record(self.compare())
        result = self.assess()
        self.assertTrue(FLOW.validate_reports(self.data, self.output, result))
        generate_reports(self.data, self.output)
        book = load_workbook(self.output / "reports/issues.xlsx")
        book.active["A2"] = "pretend everything passed"
        book.save(self.output / "reports/issues.xlsx")
        self.assertTrue(any("改写" in error for error in FLOW.validate_reports(self.data, self.output, result)))

    def test_annotations_do_not_execute_excel_formulas(self):
        self.image("actual.png", "red")
        reference = self.compare()
        self.record(reference, difference="content", explanation="Known difference")
        iid = FLOW.issue_id("desktop", "default", "title-node", "content")
        self.data["annotations"][iid] = {"note": "=1+1", "priority": "P2"}
        generate_reports(self.data, self.output)
        sheet = load_workbook(self.output / "reports/issues.xlsx").active
        self.assertEqual(sheet["D2"].value, "P2")
        self.assertEqual(sheet["F2"].data_type, "s")
        self.assertIn("=1+1", sheet["F2"].value)

    def add_second_page(self):
        (self.project / "src/second.tsx").write_text("export const y = 0;\n")
        (self.project / "src/shared.css").write_text(".title { color: black; }\n")
        node = copy.deepcopy(self.data["design"]["inventory"][0])
        node.update(id="second-title", name="Second title")
        node["rendering"]["code_refs"][0]["file"] = "src/second.tsx"
        self.data["design"]["inventory"].append(node)
        self.data["pages"].append({"id": "p2", "name": "Second synthetic page", "node_ids": ["second-title"]})
        target = copy.deepcopy(self.data["targets"][0])
        target.update(id="second-desktop", page_id="p2")
        self.data["targets"].append(target)
        self.data["modules"].append({"id": "second-heading", "page_id": "p2", "name": "Heading",
                                    "design_node_ids": ["second-title"], "source_files": ["src/second.tsx"]})
        self.data["components"] = [{"id": "shared-heading", "source_files": ["src/shared.css"],
                                   "instances": [
                                       {"id": "heading-1", "page_id": "p1", "module_id": "heading", "node_ids": ["title-node"]},
                                       {"id": "heading-2", "page_id": "p2", "module_id": "second-heading", "node_ids": ["second-title"]}]}]
        self.save_design()
        FLOW.prepare(self.data)

    def test_shared_component_change_invalidates_all_pages_and_instances(self):
        self.add_second_page()
        self.record(self.compare())
        self.record(self.compare(node="second-title", target="second-desktop"), node="second-title", target="second-desktop")
        self.assertTrue(self.assess()["complete"])
        (self.project / "src/shared.css").write_text(".title { color: blue; }\n")
        refresh(self.data, self.output)
        result = self.assess()
        self.assertEqual(result["counts"]["unverified"], 2)
        self.assertEqual({page["status"] for page in result["pages"]}, {"unverified"})
        self.assertEqual(len(result["components"][0]["instances"]), 2)

    def test_shared_component_fix_cannot_be_closed_with_only_one_page_retested(self):
        self.add_second_page()
        self.image("before.png", "gray")
        before = self.compare(actual="before.png")
        self.record(before, phase="implementation", difference="geometry", explanation="Shared offset")
        self.data["targets"][0]["baseline_pages"] = {"default": FLOW.compare(
            self.data, self.output, "desktop", "default", "@page", "design.png", "before.png")}
        (self.project / "src/shared.css").write_text(".title { left: 16px; }\n")
        self.record(self.compare())
        self.data["repairs"] = [{"issue_id": FLOW.issue_id("desktop", "default", "title-node", "geometry"),
                                 "before_comparison": before, "baseline_comparison": before}]
        result = self.assess()
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["repairs"], [])
        self.assertTrue(any("公共组件实例" in reason for reason in result["issues"][0]["reasons"]))
        self.assertEqual(result["issues"][0]["affected_instances"], ["heading-1", "heading-2"])

    def test_unchanged_page_evidence_is_reused_after_unrelated_page_change(self):
        self.add_second_page()
        self.record(self.compare())
        self.record(self.compare(node="second-title", target="second-desktop"), node="second-title", target="second-desktop")
        (self.project / "src/second.tsx").write_text("export const y = 1;\n")
        refresh(self.data, self.output)
        result = self.assess()
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["counts"]["matched"], 1)
        self.assertEqual(result["counts"]["unverified"], 1)

    def test_shared_source_dependency_cannot_omit_a_consumer_page(self):
        self.add_second_page()
        self.data["modules"][0]["source_files"].append("src/shared.css")
        self.data["modules"][1]["source_files"].append("src/shared.css")
        self.data["components"][0]["instances"].pop()
        result = self.assess("design")
        self.assertTrue(any("所有受影响页面" in error for error in result["errors"]))

    def test_each_state_is_counted_and_missing_state_does_not_default_to_matched(self):
        self.record(self.compare())
        self.data["targets"][0]["states"].append({"id": "expanded", "name": "Expanded"})
        result = self.assess()
        self.assertEqual(result["counts"], {"matched": 1, "different": 0, "unverified": 1})

    def test_unavailable_design_property_prevents_a_matched_verdict(self):
        node = self.data["design"]["inventory"][0]
        node.update(layout_status="unavailable", reason="Layout unavailable")
        self.save_design()
        self.record(self.compare())
        result = self.assess()
        self.assertEqual(result["errors"], [])
        self.assertFalse(result["complete"])

    def test_unread_design_instructions_cannot_be_ignored_when_runtime_matches(self):
        self.record(self.compare())
        self.data["design"]["instructions"]["comments"] = "unavailable"
        self.data["design"]["instruction_notes"]["comments"] = "No design credentials in synthetic run"
        result = self.assess()
        self.assertEqual(result["errors"], [])
        self.assertTrue(any("设计说明未读取" in gap["reason"] for gap in result["process_coverage"]))
        self.assertFalse(result["complete"])

    def test_visible_instance_child_cannot_be_removed_from_mapping(self):
        node = copy.deepcopy(self.data["design"]["inventory"][0])
        node.update(id="child", parent_id="title-node", kind="VECTOR", name="Child")
        self.data["design"]["inventory"].append(node)
        self.save_design()
        result = self.assess("design")
        self.assertTrue(any("每个范围节点" in error or "全部可见" in error for error in result["errors"]))

    def test_asset_without_export_authorization_is_rejected(self):
        self.data["design"]["inventory"][0]["rendering"] = {
            "mode": "asset", "export_node_id": "title-node", "format": "PNG", "file": "assets/title.png"}
        result = self.assess("design")
        self.assertTrue(any("非空 Figma 导出设置" in error for error in result["errors"]))

    def test_saved_design_tree_cannot_be_silently_changed(self):
        self.data["design"]["inventory"][0]["visible"] = False
        result = self.assess("design")
        self.assertTrue(any("读取结果不一致" in error for error in result["errors"]))

    def test_cli_runs_from_installed_files_and_strict_exit_codes_are_meaningful(self):
        # Exercise the actual command entry points, not only in-process helpers.
        from scripts.install_ui_skill import install
        (self.project / ".git").mkdir()
        install(self.project)
        installed_tools = self.project / ".agents/skills/ui-implementation/tools"
        checklist = self.output / "run.json"
        FLOW.write_json(checklist, self.data)
        command = [sys.executable, str(installed_tools / "run_ui.py"), "--checklist", str(checklist)]
        prepared = subprocess.run(command + ["prepare"], capture_output=True, text=True)
        self.assertEqual(prepared.returncode, 0, prepared.stderr)
        reported = subprocess.run(command + ["report"], capture_output=True, text=True)
        self.assertEqual(reported.returncode, 0, reported.stderr)
        gate = [sys.executable, str(installed_tools / "check_run.py"), "--checklist", str(checklist), "--stage", "final"]
        pending = subprocess.run(gate, capture_output=True, text=True)
        self.assertEqual(pending.returncode, 3, pending.stdout + pending.stderr)
        compared = subprocess.run(command + ["compare", "--target", "desktop", "--state", "default",
                                            "--node", "title-node", "--design", "design.png", "--actual", "actual.png"],
                                  capture_output=True, text=True)
        self.assertEqual(compared.returncode, 0, compared.stderr)
        checks = self.output / "checks.json"
        FLOW.write_json(checks, self.checks())
        implemented = subprocess.run(command + ["record", "--phase", "implementation", "--target", "desktop", "--state", "default",
                                               "--node", "title-node", "--comparison", compared.stdout.strip(),
                                               "--checks", str(checks)], capture_output=True, text=True)
        self.assertEqual(implemented.returncode, 0, implemented.stderr)
        recorded = subprocess.run(command + ["record", "--phase", "final", "--target", "desktop", "--state", "default",
                                            "--node", "title-node", "--comparison", compared.stdout.strip(),
                                            "--checks", str(checks)], capture_output=True, text=True)
        self.assertEqual(recorded.returncode, 0, recorded.stderr)
        page = subprocess.run(command + ["compare", "--target", "desktop", "--state", "default",
                                         "--node", "@page", "--design", "design.png", "--actual", "actual.png",
                                         "--page-role", "final"], capture_output=True, text=True)
        self.assertEqual(page.returncode, 0, page.stderr)
        reported = subprocess.run(command + ["report"], capture_output=True, text=True)
        self.assertEqual(reported.returncode, 0, reported.stderr)
        complete = subprocess.run(gate, capture_output=True, text=True)
        self.assertEqual(complete.returncode, 0, complete.stdout + complete.stderr)


if __name__ == "__main__":
    unittest.main()
