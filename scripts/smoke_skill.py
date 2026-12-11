#!/usr/bin/env python3
"""Exercise two real browser pages and one shared CSS repair through schema v4."""
import argparse
import copy
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.install_ui_skill import install
from ui_acceptance.collect import collect_web


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--channel")
    parser.add_argument("--out", default="outputs/skill-smoke")
    args = parser.parse_args()
    destination = (ROOT / args.out).resolve()
    if destination.exists():
        raise SystemExit("Use a fresh --out")
    project = destination / "synthetic-project"
    output = project / "outputs/run"
    output.mkdir(parents=True)
    (project / ".git").mkdir()
    install(project)
    installed = project / ".agents/skills/ui-implementation/tools"
    sys.path.insert(0, str(installed))
    import workflow as flow
    from run_ui import generate_reports, refresh
    from PIL import Image

    style = "body{margin:0;background:#eef4f4;font-family:Arial,sans-serif}#card{position:absolute;left:16px;top:100px;width:280px;height:180px;background:white;border-radius:12px;padding:16px;box-sizing:border-box}h1{font-size:20px;margin:0}"
    content = '<main id="card"><h1>UI fixture</h1><p>Shared component</p></main>'
    (project / "design.html").write_text(f"<!doctype html><meta charset='utf-8'><style>{style}</style>{content}")
    for name in ("one.html", "two.html"):
        (project / name).write_text(f"<!doctype html><meta charset='utf-8'><link rel='stylesheet' href='shared.css'>{content}")
    (project / "shared.css").write_text(style.replace("left:16px", "left:24px"))
    data = {"schema_version": 4, "project_root": "../..",
            "design": {"figma_url": "https://figma.example/synthetic-browser-fixture", "page": "Synthetic",
                       "version": "fixture-v1", "units": "CSS px", "node_snapshot": "design.json", "export_manifest": "exports.json",
                       "instructions": {key: "empty" for key in ("comments", "annotations", "measurements")}, "instruction_notes": {},
                       "node_count": 2, "inventory": []},
            "pages": [], "targets": [], "modules": [], "components": [{"id": "shared-card", "source_files": ["shared.css"], "instances": []}],
            "implementation": {"reviews": []}, "final": {"reviews": []}, "repairs": [], "annotations": {}}
    for index, source in enumerate(("one.html", "two.html"), 1):
        nid, pid, mid, tid = f"card-{index}", f"page-{index}", f"module-{index}", f"desktop-{index}"
        data["design"]["inventory"].append({"id": nid, "parent_id": None, "name": "Card", "kind": "FRAME",
            "visibility_status": "read", "visible": True, "bbox": {"x": 16, "y": 100, "width": 280, "height": 180},
            "design_status": "read", "layout": {"mode": "fixed"}, "layout_status": "read", "export_status": "read", "export_settings": [],
            "rendering": {"mode": "code", "code_refs": [{"file": source, "locator": "#card"}]}})
        data["pages"].append({"id": pid, "name": f"Synthetic page {index}", "node_ids": [nid]})
        data["targets"].append({"id": tid, "page_id": pid, "platform": "Web", "device": "PC", "viewport": "360x640",
                                "runtime": "Chromium desktop DPR1 synthetic fixture", "data_id": "fixture-v1",
                                "states": [{"id": "default", "name": "Default"}]})
        data["modules"].append({"id": mid, "page_id": pid, "name": "Card", "design_node_ids": [nid], "source_files": [source]})
        data["components"][0]["instances"].append({"id": f"instance-{index}", "page_id": pid, "module_id": mid, "node_ids": [nid]})
    flow.write_json(output / "design.json", {"figma_url": data["design"]["figma_url"], "page": "Synthetic", "node_count": 2,
                    "nodes": [{key: value for key, value in node.items() if key != "rendering"} for node in data["design"]["inventory"]]})
    flow.write_json(output / "exports.json", {"exports": []})
    flow.prepare(data)

    class Handler(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=str(project)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = {"type": "web", "device": "PC", "viewport": {"width": 360, "height": 640}, "dpr": 1, "ready_selector": "#card"}
        if args.channel:
            base["channel"] = args.channel
        def capture(route, name):
            folder = output / "captures" / name
            folder.mkdir(parents=True)
            config = {**base, "url": f"http://127.0.0.1:{server.server_port}/{route}"}
            snapshot, screenshot = collect_web(config, {"card": {"selector": "#card"}}, folder, ROOT)
            actual_x = next(item["bbox"]["x"] for item in snapshot["elements"] if item.get("selector") == "#card")
            full = folder / "page.png"
            with Image.open(screenshot) as image:
                image.save(full)
                image.crop((0, 80, 340, 300)).save(folder / "card.png")
            return full.relative_to(output).as_posix(), (folder / "card.png").relative_to(output).as_posix(), actual_x
        design_full, design_crop, design_x = capture("design.html", "design")
        assert design_x == 16
        baselines = {}
        for index, source in enumerate(("one.html", "two.html"), 1):
            tid, nid = f"desktop-{index}", f"card-{index}"
            full, crop, x = capture(source, f"before-{index}")
            assert x == 24, x
            baseline = flow.compare(data, output, tid, "default", nid, design_crop, crop)
            baselines[tid] = baseline
            page_baseline = flow.compare(data, output, tid, "default", "@page", design_full, full)
            data["targets"][index - 1]["baseline_pages"] = {"default": page_baseline}
            checks = {check: {"result": "matched"} for check in flow.REVIEW_CHECKS}
            checks["geometry"] = {"result": "different", "reason": "Synthetic card x: design 16px, runtime 24px, delta 8px", "priority": "P1"}
            flow.record_checks(data, output, "implementation", tid, "default", nid, baseline, checks,
                               "Known 8px horizontal offset; registered as geometry difference")
        before = flow.assess(data, output, "implementation")
        assert not before["errors"] and len(before["issues"]) == 2, before
        (project / "shared.css").write_text(style)
        for index, source in enumerate(("one.html", "two.html"), 1):
            tid, nid = f"desktop-{index}", f"card-{index}"
            full, crop, x = capture(source, f"after-{index}")
            assert x == 16, x
            final = flow.compare(data, output, tid, "default", nid, design_crop, crop)
            checks = {check: {"result": "matched"} for check in flow.REVIEW_CHECKS}
            flow.record_checks(data, output, "final", tid, "default", nid, final, checks)
            page = flow.compare(data, output, tid, "default", "@page", design_full, full)
            data["final"]["reviews"][index - 1]["page_comparison"] = page
            data["repairs"].append({"issue_id": flow.issue_id(tid, "default", nid, "geometry"),
                                    "before_comparison": baselines[tid], "baseline_comparison": baselines[tid]})
        result = generate_reports(data, output)
        assert result["complete"] and len(result["repairs"]) == 2, result
        assert not flow.validate_reports(data, output, result)
        checklist = output / "run.json"
        flow.write_json(checklist, data)
        gate = subprocess.run([sys.executable, str(installed / "check_run.py"), "--checklist", str(checklist), "--stage", "final"], capture_output=True, text=True)
        assert gate.returncode == 0, gate.stdout + gate.stderr
        (project / "shared.css").write_text(style.replace("left:16px", "left:32px"))
        stale = flow.assess(data, output, "final")
        assert stale["errors"], "Shared source changes must invalidate the final evidence"
        candidate = copy.deepcopy(data)
        refresh(candidate, output)
        invalidated = flow.assess(candidate, output, "final")
        assert invalidated["counts"]["unverified"] == 2, invalidated
        (project / "shared.css").write_text(style)
        print(json.dumps({"status": "passed", "pages": 2, "shared_component_repairs": 1,
                          "verified_instances": 2, "stale_instances_blocked": 2,
                          "reports": str(output / "reports")}, ensure_ascii=False))
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


if __name__ == "__main__":
    main()
