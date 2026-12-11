#!/usr/bin/env python3
"""Strict gate for the installed UI workflow; exit 3 means incomplete coverage."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from workflow import assess, validate_reports


def main(argv=None):
    parser = argparse.ArgumentParser(description="校验 UI 证据并计算完成状态")
    parser.add_argument("--checklist", required=True, type=Path)
    parser.add_argument("--stage", required=True, choices=("design", "implementation", "final"))
    args = parser.parse_args(argv)
    try:
        path = args.checklist.resolve()
        data = json.loads(path.read_text(encoding="utf-8"))
        result = assess(data, path.parent, args.stage)
        if args.stage == "final" and not result["errors"]:
            result["errors"].extend(validate_reports(data, path.parent, result))
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        print(f"执行失败：{exc}")
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result["errors"]:
        return 2
    if args.stage == "design":
        return 0
    if result["coverage"] or result["page_coverage"] or result["process_coverage"]:
        return 3
    return 1 if result["issues"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
