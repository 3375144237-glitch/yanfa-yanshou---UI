import copy
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from openpyxl import Workbook, load_workbook
from openpyxl.drawing.image import Image as SheetImage
from PIL import Image as RasterImage


ROOT = Path(__file__).resolve().parents[1]
CHECK_PATH = ROOT / ".agents/skills/ui-implementation/tools/check_run.py"
SPEC = importlib.util.spec_from_file_location("ui_skill_check_run_v2", CHECK_PATH)
GATE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(GATE)


class SkillContractTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.output = self.base / "outputs"
        self.project = self.base / "project"
        (self.output / "evidence").mkdir(parents=True)
        (self.project / "src").mkdir(parents=True)
        (self.project / "src/page.tsx").write_text("export const title = 'Report';\n", encoding="utf-8")
        for name in ("module-default.png", "module-expanded.png", "final-default.png", "final-expanded.png"):
            RasterImage.new("RGB", (200, 80), "white").save(self.output / "evidence" / name)
        for name in ("repaired.xlsx", "acceptance.xlsx"):
            workbook = Workbook()
            workbook.active.title = "已修复问题记录" if name == "repaired.xlsx" else "验收记录"
            workbook.active.append(["位置", "修复前", "修复后", "问题描述", "修复状态", "备注"]
                                  if name == "repaired.xlsx" else ["设备", "截图", "问题描述", "优先级", "验收状态", "备注"])
            if name == "repaired.xlsx":
                workbook.active.append(["修复结论", "", "本轮已完成并通过视觉复验的修复共 0 项。", "", "", ""])
                workbook.active.add_image(SheetImage(str(self.output / "evidence/final-default.png")), "B2")
            workbook.save(self.output / name)
        (self.output / "design-export-manifest.json").write_text(json.dumps({"exports": []}), encoding="utf-8")
        self.data = self.make_valid_data()
        self.save_node_snapshot()

    def tearDown(self):
        self.temp.cleanup()

    def make_valid_data(self):
        node = {
            "id": "title-node", "parent_id": None, "name": "Title", "kind": "TEXT",
            "visibility_status": "read", "visible": True,
            "bbox": {"x": 0, "y": 0, "width": 100, "height": 24}, "design_status": "read",
            "layout": {"mode": "fixed"}, "layout_status": "read",
            "export_status": "read", "export_settings": [],
            "rendering": {"mode": "code", "code_refs": [{"file": "src/page.tsx", "locator": ".report-title"}]},
        }

        def review(target, state, evidence):
            return {
                "target_id": target, "state_id": state, "status": "compared",
                "runtime": "Chrome desktop", "viewport": "720x1200",
                "reviewed_node_ids": ["title-node"], "unverified_node_ids": [],
                "node_verdicts": [{"node_id": "title-node", "result": "matched", "issue_ids": []}],
                "checks": {"node_ids": ["title-node"], "required": sorted(GATE.REVIEW_CHECKS),
                           "completed": sorted(GATE.REVIEW_CHECKS), "not_applicable": {}},
                "evidence_by_node": [{"node_id": "title-node", "path": f"evidence/{evidence}"}],
            }

        comparisons = [review("web", "default", "module-default.png"),
                       review("web", "expanded", "module-expanded.png")]
        return {
            "schema_version": 3,
            "project_root": "../project",
            "design": {
                "figma_url": "https://figma.example/file/node",
                "page": "Report", "version": "v1", "units": "CSS px",
                "instructions": {k: "empty" for k in ("comments", "annotations", "measurements")},
                "instruction_notes": {k: "" for k in ("comments", "annotations", "measurements")},
                "node_count": 1, "node_snapshot": "design-node-snapshot.json",
                "export_manifest": "design-export-manifest.json", "inventory": [node],
            },
            "targets": [{"id": "web", "platform": "Web", "device": "PC", "viewport": "720x1200",
                         "states": [{"id": "default", "name": "Default"}, {"id": "expanded", "name": "Expanded"}]}],
            "modules": [{"id": "hero", "design_node_ids": ["title-node"], "status": "complete",
                         "source_files": ["src/page.tsx"], "comparisons": comparisons}],
            "final": {
                "review_complete": True, "retested_after_last_change": True,
                "source_files": ["src/page.tsx"], "source_sha256": "",
                "reviews": [review("web", "default", "final-default.png"),
                            review("web", "expanded", "final-expanded.png")],
                "unresolved": [], "skill_repairs": [], "repaired_issues_workbook": "repaired.xlsx",
                "acceptance_workbook": "acceptance.xlsx", "unverified_ranges": [],
                "repaired_overview_evidence": "evidence/final-default.png",
            },
        }

    def validate(self, stage):
        return GATE.validate(self.data, self.output, stage)

    def save_node_snapshot(self):
        fields = ("id", "parent_id", "name", "kind", "visibility_status", "visible", "bbox",
                  "design_status", "layout", "layout_status", "export_settings", "export_status")
        nodes = [{field: node.get(field) for field in fields} for node in self.data["design"]["inventory"]]
        snapshot = {"figma_url": self.data["design"]["figma_url"], "page": self.data["design"]["page"],
                    "node_count": len(nodes), "nodes": nodes}
        (self.output / "design-node-snapshot.json").write_text(json.dumps(snapshot), encoding="utf-8")

    def test_all_stages_accept_per_node_and_per_state_evidence(self):
        self.data["final"]["source_sha256"] = GATE.source_digest(self.project, ["src/page.tsx"], [])
        for stage in ("design", "implementation", "final"):
            with self.subTest(stage=stage):
                self.assertEqual(self.validate(stage), [])

    def test_legacy_checklist_is_rejected(self):
        for version in (1, 2):
            with self.subTest(version=version):
                self.data["schema_version"] = version
                self.assertTrue(any("schema_version 3" in error for error in self.validate("design")))

    def test_every_reviewed_node_needs_an_explicit_match_or_difference_result(self):
        self.data["modules"][0]["comparisons"][0].pop("node_verdicts")
        errors = self.validate("implementation")
        self.assertTrue(any("node_verdicts" in error for error in errors), errors)

    def test_zero_repair_ledger_requires_an_embedded_page_screenshot(self):
        self.data["final"]["source_sha256"] = GATE.source_digest(self.project, ["src/page.tsx"], [])
        workbook = load_workbook(self.output / "repaired.xlsx")
        workbook.active._images = []
        workbook.save(self.output / "repaired.xlsx")
        errors = self.validate("final")
        self.assertTrue(any("零项修复表必须嵌入" in error for error in errors), errors)

    def test_visible_instance_child_cannot_be_skipped_from_module_mapping(self):
        child = copy.deepcopy(self.data["design"]["inventory"][0])
        child.update(id="child-node", parent_id="title-node", name="Visible child", kind="VECTOR")
        self.data["design"]["inventory"].append(child)
        self.data["design"]["node_count"] = 2
        self.save_node_snapshot()
        errors = self.validate("implementation")
        self.assertTrue(any("child-node" in error and "未映射" in error for error in errors), errors)

    def test_inventory_visibility_cannot_disagree_with_saved_figma_node_tree(self):
        self.data["design"]["inventory"][0]["visible"] = False
        errors = self.validate("design")
        self.assertTrue(any("visible: 与保存的 Figma 节点读取结果不一致" in error for error in errors), errors)

    def test_each_reviewed_element_needs_its_own_local_evidence(self):
        child = copy.deepcopy(self.data["design"]["inventory"][0])
        child.update(id="child-node", parent_id="title-node", name="Child", kind="VECTOR")
        self.data["design"]["inventory"].append(child)
        self.data["design"]["node_count"] = 2
        self.save_node_snapshot()
        module = self.data["modules"][0]
        module["design_node_ids"].append("child-node")
        for review in module["comparisons"]:
            review["reviewed_node_ids"].append("child-node")
            review["checks"]["node_ids"].append("child-node")
            review["evidence_by_node"].append({"node_id": "child-node", "path": review["evidence_by_node"][0]["path"]})
        for review in self.data["final"]["reviews"]:
            review["reviewed_node_ids"].append("child-node")
            review["checks"]["node_ids"].append("child-node")
            review["evidence_by_node"].append({"node_id": "child-node", "path": review["evidence_by_node"][0]["path"]})
        errors = self.validate("implementation")
        self.assertTrue(any("不能用一张总图复用" in error for error in errors), errors)

    def test_each_declared_interaction_state_needs_its_own_final_evidence(self):
        self.data["final"]["reviews"].pop()
        errors = self.validate("final")
        self.assertTrue(any("final.reviews" in error and "expanded" in error for error in errors), errors)

    def test_image_without_explicit_export_settings_is_rejected(self):
        node = self.data["design"]["inventory"][0]
        node.update(kind="IMAGE", rendering={"mode": "asset", "export_node_id": "title-node",
                                               "format": "PNG", "file": "assets/title.png"})
        self.save_node_snapshot()
        (self.project / "assets").mkdir()
        (self.project / "assets/title.png").write_bytes(b"synthetic image")
        errors = self.validate("design")
        self.assertTrue(any("未标记导出属性不能贴图" in error for error in errors), errors)
        self.assertTrue(any("非空 Figma 导出设置" in error for error in errors), errors)

    def test_image_requires_matching_node_export_manifest_and_file(self):
        node = self.data["design"]["inventory"][0]
        node.update(kind="IMAGE", export_settings=[{"format": "PNG"}],
                    rendering={"mode": "asset", "export_node_id": "title-node",
                               "format": "PNG", "file": "assets/title.png"})
        self.save_node_snapshot()
        (self.project / "assets").mkdir()
        (self.project / "assets/title.png").write_bytes(b"synthetic image")
        settings = [{"format": "PNG"}]
        (self.output / "design-node.json").write_text(json.dumps({"id": "title-node", "exportSettings": settings}), encoding="utf-8")
        manifest = {"exports": [{"node_id": "title-node", "source_url": "https://figma.example/file?node-id=title-node",
                                  "property": "exportSettings", "settings": settings,
                                  "evidence": "design-node.json",
                                  "formats": ["PNG"], "file": "assets/title.png"}]}
        (self.output / "design-export-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        self.assertEqual(self.validate("design"), [])

    def test_declared_export_must_match_saved_figma_node_payload(self):
        self.data["design"]["inventory"][0].update(
            kind="IMAGE", export_settings=[{"format": "PNG"}],
            rendering={"mode": "asset", "export_node_id": "title-node",
                       "format": "PNG", "file": "assets/title.png"})
        self.save_node_snapshot()
        (self.project / "assets").mkdir()
        (self.project / "assets/title.png").write_bytes(b"synthetic image")
        (self.output / "design-node.json").write_text(json.dumps({"id": "title-node", "exportSettings": []}), encoding="utf-8")
        manifest = {"exports": [{"node_id": "title-node", "source_url": "https://figma.example/file?node-id=title-node",
                                  "property": "exportSettings", "settings": [{"format": "PNG"}],
                                  "evidence": "design-node.json", "formats": ["PNG"], "file": "assets/title.png"}]}
        (self.output / "design-export-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        errors = self.validate("design")
        self.assertTrue(any("Figma 节点读取结果未找到相同的 exportSettings" in error for error in errors), errors)

    def test_repair_ledger_and_workbook_issue_ids_must_match(self):
        self.data["final"]["source_sha256"] = GATE.source_digest(self.project, ["src/page.tsx"], [])
        repair = {
            "id": "R-001", "status": "repaired", "node_ids": ["title-node"],
            "description": "标题位置偏差", "before_evidence": "evidence/module-default.png",
            "after_evidence": "evidence/final-comparison.png",
            "visual_review": {
                "result": "matched", "target_id": "web", "state_id": "default",
                "reviewed_node_ids": ["title-node"],
                "design_evidence": "evidence/module-default.png",
                "actual_evidence": "evidence/final-default.png",
                "comparison_evidence": "evidence/final-comparison.png",
                "node_reviews": [{"node_id": "title-node", "result": "matched",
                                  "design_evidence": "evidence/module-default.png",
                                  "actual_evidence": "evidence/final-default.png"}],
            },
            "property_retest": {"result": "resolved", "issue_id": "R-001", "target_id": "web",
                                "state_id": "default", "report": "property-retest.json"},
        }
        self.data["final"]["skill_repairs"] = [repair]
        (self.output / "property-retest.json").write_text(json.dumps({
            "retest": [{"id": "R-001", "result": "resolved"}],
            "issue_history": [{"finding": {"id": "R-001"}, "result": "resolved"}],
        }), encoding="utf-8")
        errors = self.validate("final")
        self.assertTrue(any("《已修复问题记录》工作簿" in error for error in errors), errors)
        comparison = self.output / "evidence/final-comparison.png"
        RasterImage.new("RGB", (200, 80), "white").save(comparison)
        workbook = Workbook()
        workbook.active.title = "已修复问题记录"
        workbook.active.append(["位置", "修复前", "修复后", "问题描述", "修复状态", "备注"])
        workbook.active.append(["首页-标题", "修复前实际局部图", "修复后对照图", "[R-001] 标题位置偏差", "已修复", ""])
        workbook.active.add_image(SheetImage(str(self.output / "evidence/module-default.png")), "B2")
        workbook.active.add_image(SheetImage(str(comparison)), "C2")
        workbook.save(self.output / "repaired.xlsx")
        self.assertEqual(self.validate("final"), [])

        placeholder = self.output / "evidence/placeholder.png"
        placeholder.write_bytes(b"this is not a screenshot")
        self.data["final"]["skill_repairs"][0]["visual_review"]["node_reviews"][0]["design_evidence"] = "evidence/placeholder.png"
        errors = self.validate("final")
        self.assertTrue(any("必须是可读取的设计稿截图" in error for error in errors), errors)
        self.data["final"]["skill_repairs"][0]["visual_review"]["node_reviews"][0]["design_evidence"] = "evidence/module-default.png"

        wrong_image = self.output / "evidence/wrong.png"
        RasterImage.new("RGB", (200, 80), "blue").save(wrong_image)
        wrong_workbook = Workbook()
        wrong_sheet = wrong_workbook.active
        wrong_sheet.title = "已修复问题记录"
        wrong_sheet.append(["位置", "修复前", "修复后", "问题描述", "修复状态", "备注"])
        wrong_sheet.append(["首页-标题", "修复前实际局部图", "修复后对照图", "[R-001] 标题位置偏差", "已修复", ""])
        wrong_sheet.add_image(SheetImage(str(self.output / "evidence/module-default.png")), "B2")
        wrong_sheet.add_image(SheetImage(str(wrong_image)), "C2")
        wrong_workbook.save(self.output / "repaired.xlsx")
        errors = self.validate("final")
        self.assertTrue(any("必须与 visual_review.comparison_evidence 完全一致" in error
                            for error in errors), errors)

        workbook = Workbook()
        workbook.active.title = "已修复问题记录"
        workbook.active.append(["位置", "修复前", "修复后", "问题描述", "修复状态", "备注"])
        workbook.active.append(["首页-标题", "修复前实际局部图", "修复后对照图", "[R-001] 标题位置偏差", "已修复", ""])
        workbook.active.add_image(SheetImage(str(self.output / "evidence/module-default.png")), "B2")
        workbook.active.add_image(SheetImage(str(comparison)), "C2")
        workbook.save(self.output / "repaired.xlsx")
        saved_visual = self.data["final"]["skill_repairs"][0].pop("visual_review")
        errors = self.validate("final")
        self.assertTrue(any("visual_review" in error for error in errors), errors)
        self.data["final"]["skill_repairs"][0]["visual_review"] = saved_visual

        workbook = load_workbook(self.output / "repaired.xlsx")
        workbook.active["E2"] = "待验证"
        workbook.save(self.output / "repaired.xlsx")
        self.assertTrue(any("清单状态与工作簿修复状态不一致" in error for error in self.validate("final")))

    def test_unresolved_issue_id_must_appear_in_acceptance_workbook(self):
        self.data["final"]["source_sha256"] = GATE.source_digest(self.project, ["src/page.tsx"], [])
        issue = {"id": "U-001", "result": "different", "status": "待修复",
                 "reason": "标题位置与设计稿不一致", "node_ids": ["title-node"],
                 "target_id": "web", "state_id": "default", "device": "PC", "priority": "P1",
                 "screenshot": "evidence/finding.png"}
        self.data["final"]["unresolved"] = [issue]
        self.data["final"]["reviews"][0]["node_verdicts"] = [
            {"node_id": "title-node", "result": "different", "issue_ids": ["U-001"]}]
        finding = self.output / "evidence/finding.png"
        RasterImage.new("RGB", (200, 80), "red").save(finding)
        self.assertTrue(any("验收主表" in error for error in self.validate("final")))
        workbook = load_workbook(self.output / "acceptance.xlsx")
        workbook.active.append(["PC", "evidence/finding.png", "[U-001] 标题位置与设计稿不一致",
                                "P1", "待修复", ""])
        workbook.active.add_image(SheetImage(str(finding)), "B2")
        workbook.save(self.output / "acceptance.xlsx")
        self.assertEqual(self.validate("final"), [])

        workbook.active["B2"] = None
        workbook.save(self.output / "acceptance.xlsx")
        self.assertEqual(self.validate("final"), [])

        workbook = Workbook()
        workbook.active.title = "验收记录"
        workbook.active.append(["设备", "截图", "问题描述", "优先级", "验收状态", "备注"])
        workbook.active.append(["PC", "evidence/finding.png", "[U-001] 标题位置与设计稿不一致",
                                "P1", "待修复", ""])
        workbook.save(self.output / "acceptance.xlsx")
        self.assertTrue(any("截图”单元格必须嵌入" in error for error in self.validate("final")))

    def test_pending_skill_fix_is_kept_out_of_repaired_ledger(self):
        self.data["final"]["source_sha256"] = GATE.source_digest(self.project, ["src/page.tsx"], [])
        pending = {"id": "R-002", "status": "pending", "node_ids": ["title-node"],
                   "description": "标题视觉效果仍待确认", "reason": "设计稿和修复后页面尚未完成对照"}
        self.data["final"]["skill_repairs"] = [pending]
        final_review = self.data["final"]["reviews"][0]
        final_review.update(status="unavailable", reason=pending["reason"],
                            reviewed_node_ids=[], unverified_node_ids=["title-node"],
                            node_verdicts=[{"node_id": "title-node", "result": "unverified",
                                            "issue_ids": ["R-002"]}],
                            evidence_by_node=[])
        final_review["checks"]["node_ids"] = []
        self.data["final"]["unverified_ranges"] = [
            {"target_id": "web", "state_id": "default", "node_ids": ["title-node"],
             "reason": pending["reason"]}]
        issue = {"id": "R-002", "result": "unverified", "status": "待确认",
                 "reason": pending["reason"], "node_ids": ["title-node"],
                 "target_id": "web", "state_id": "default", "device": "PC", "priority": "待评估",
                 "screenshot": "evidence/final-default.png"}
        self.data["final"]["unresolved"] = [issue]
        acceptance = load_workbook(self.output / "acceptance.xlsx")
        acceptance.active.append(["PC", "evidence/final-default.png", "[R-002] 标题视觉效果仍待确认",
                                  "待评估", "待确认", ""])
        acceptance.active.add_image(SheetImage(str(self.output / "evidence/final-default.png")), "B2")
        acceptance.save(self.output / "acceptance.xlsx")
        self.assertEqual(self.validate("final"), [])

        repaired = load_workbook(self.output / "repaired.xlsx")
        repaired.active.append(["首页-标题", "", "", "[R-002] 标题视觉效果仍待确认", "待验证", pending["reason"]])
        repaired.save(self.output / "repaired.xlsx")
        self.assertTrue(any("待验证问题不能出现在《已修复问题记录》工作簿中" in error
                            for error in self.validate("final")))

    def test_partial_review_must_list_every_unverified_node(self):
        review = self.data["modules"][0]["comparisons"][0]
        review["status"] = "partial"
        review["reviewed_node_ids"] = []
        review["unverified_node_ids"] = []
        review["checks"]["node_ids"] = []
        review["evidence_by_node"] = []
        errors = self.validate("implementation")
        self.assertTrue(any("必须覆盖该模块全部范围节点" in error for error in errors), errors)


if __name__ == "__main__":
    unittest.main()
