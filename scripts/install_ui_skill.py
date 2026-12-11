#!/usr/bin/env python3
"""Install the UI implementation skill into an existing Git project."""

import argparse
import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = Path(".agents/skills/ui-implementation")
START = "<!-- ui-implementation:start -->"
END = "<!-- ui-implementation:end -->"
RULE = f"""{START}
## 按设计实现 UI

- 新建或修改 UI 前，先读 [UI 实现规则]({SKILL.as_posix()}/SKILL.md) 和《问题与报错日志.md》，再读取 Figma 画板、评论及项目组件与平台规范。
- 使用 schema_version 4。逐页面、状态和节点建立范围，缺省结论为未验收；从实际逐项 checks 计算节点和父级完成状态，不能直接填写总体通过或 resolved/repaired。
- 使用随附 `tools/run_ui.py` 留存源码快照、生成同尺寸对照、记录逐项差异并统一出表。自动复验通过仍标待验证；只有源码变化、同条件设计对照及原始基线回归均通过才计已修复。两表必须嵌图，临时出表脚本不能代替最终入口。
- 公共组件记录全部页面实例和依赖。改动使受影响证据失效；未改动模块可复用同条件且依赖哈希一致的逐项证据。每阶段运行 `tools/check_run.py`；旧版清单、遗留差异和未验收范围不能宣称全部完成。
- 页面可运行后，用已安装的 [UI 验收规则]({Path('.agents/skills/ui-acceptance').as_posix()}/SKILL.md) 独立验收。最终回复主动总结阶段状态、逐节点覆盖数、未验收项和证据，不等用户追问。
{END}
"""
INSTALL_FILES = (
    Path(".agents/skills/ui-implementation/SKILL.md"),
    Path(".agents/skills/ui-implementation/COPY-CLASSIFICATION.md"),
    Path(".agents/skills/ui-implementation/templates/run-checklist.json"),
    Path(".agents/skills/ui-implementation/tools/check_run.py"),
    Path(".agents/skills/ui-implementation/tools/design_contract.py"),
    Path(".agents/skills/ui-implementation/tools/workflow.py"),
    Path(".agents/skills/ui-implementation/tools/run_ui.py"),
    Path(".agents/skills/ui-implementation/references/workflow.md"),
    Path(".agents/skills/ui-acceptance/SKILL.md"),
)
ISSUE_LOG = Path("问题与报错日志.md")


def project_path(project, relative):
    path = project / relative
    if any(part.is_symlink() for part in (path, *path.parents) if part != project and project in part.parents):
        raise ValueError(f"安装路径不能是符号链接：{relative}")
    return path


def install(project, upgrade=False):
    project = project.resolve(strict=True)
    if not (project / ".git").exists():
        raise ValueError("请选择研发 Git 仓库根目录")
    if project == ROOT:
        raise ValueError("请选择研发仓库，不能安装到工具仓库本身")

    override = project_path(project, Path("AGENTS.override.md"))
    override_active = override.exists() and override.read_text(encoding="utf-8-sig").strip()
    agents = override if override_active else project_path(project, Path("AGENTS.md"))
    before = agents.read_bytes() if agents.exists() else b""
    start, end, rule = START.encode(), END.encode(), RULE.encode()
    if b"\r\n" in before:
        rule = rule.replace(b"\n", b"\r\n")
    rule_block = rule.rstrip(b"\r\n")
    if start in before or end in before:
        if before.count(start) != 1 or before.count(end) != 1:
            raise ValueError(f"{agents.name} 中的安装标记不完整；请先核对后手动合并")
        start_index, end_index = before.index(start), before.index(end) + len(end)
        current_block = before[start_index:end_index]
        if current_block == rule_block:
            updated = before
        elif upgrade:
            updated = before[:start_index] + rule_block + before[end_index:]
        else:
            raise ValueError(f"{agents.name} 的受管安装区块已过期；使用 --upgrade 更新该区块")
    else:
        separator = b"\r\n" if b"\r\n" in before else b"\n"
        bom = b"\xef\xbb\xbf" if before.startswith(b"\xef\xbb\xbf") else b""
        updated = bom + rule + (separator + before[len(bom):] if before[len(bom):] else b"")

    pending = {}
    backups = {}
    if upgrade and updated != before and before:
        suffix = hashlib.sha256(before).hexdigest()[:10]
        backup = agents.with_name(f"{agents.name}.previous-{suffix}")
        if backup.exists() and backup.read_bytes() != before:
            raise ValueError(f"升级备份冲突：{backup}")
        backups[backup] = before
    for relative in INSTALL_FILES:
        destination = project_path(project, relative)
        source = (ROOT / relative).read_bytes()
        if destination.exists():
            existing = destination.read_bytes()
            if existing != source:
                if not upgrade:
                    raise ValueError(f"{relative} 已有不同内容；核对新旧差异后使用 --upgrade 更新，旧版会保留备份")
                suffix = hashlib.sha256(existing).hexdigest()[:10]
                backup = destination.with_name(f"{destination.name}.previous-{suffix}")
                if backup.exists() and backup.read_bytes() != existing:
                    raise ValueError(f"升级备份冲突：{backup}")
                backups[backup] = existing
                pending[destination] = source
        else:
            pending[destination] = source

    issue_log = project_path(project, ISSUE_LOG)
    if issue_log.exists() and not issue_log.is_file():
        raise ValueError(f"{ISSUE_LOG} 必须是普通文件")
    if not issue_log.exists():
        pending[issue_log] = (ROOT / ISSUE_LOG).read_bytes()

    for backup, content in backups.items():
        backup.parent.mkdir(parents=True, exist_ok=True)
        if not backup.exists():
            with backup.open("xb") as output:
                output.write(content)
    for destination, content in pending.items():
        destination.parent.mkdir(parents=True, exist_ok=True)
        mode = "wb" if destination.exists() else "xb"
        with destination.open(mode) as output:
            output.write(content)
    if updated != before:
        agents.write_bytes(updated)
    return agents


def main():
    parser = argparse.ArgumentParser(description="开工前将 UI 实现规则装入研发项目")
    parser.add_argument("--project", required=True, type=Path, help="研发 Git 仓库根目录")
    parser.add_argument("--upgrade", action="store_true", help="更新受管规则区块和 Skill，并将替换的项目副本保留为 .previous-<hash>")
    args = parser.parse_args()
    try:
        agents = install(args.project, upgrade=args.upgrade)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"安装未完成：{exc}\n")
    print(f"UI 实现规则已就绪：{agents}")
    print(f"实现 Skill：{agents.parent / SKILL / 'SKILL.md'}")
    print(f"验收 Skill：{agents.parent / '.agents/skills/ui-acceptance/SKILL.md'}")
    print(f"问题与报错日志：{agents.parent / ISSUE_LOG}")


if __name__ == "__main__":
    main()
