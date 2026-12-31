#!/usr/bin/env python3
"""Validate naming and raw-pending decisions recorded in the media manifest."""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord
_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)
import argparse
from atomic_write import atomic_write_text
from collections import Counter
from pathlib import Path

from media import analysis_dir, load_manifest, now_iso, project_path


if __package__ and "." in __package__:
    from ..constants import (
        SEVERITY_ORDER,
    )
else:
    import sys as _sys
    from pathlib import Path as _Path
    _sdir = str(_Path(__file__).resolve().parents[1])
    if _sdir not in _sys.path:
        _sys.path.insert(0, _sdir)
    from constants import (
        SEVERITY_ORDER,
    )


def format_dimensions(item: JsonRecord) -> str:
    width = item.get("width")
    height = item.get("height")
    if width and height:
        return f"{width} x {height}"
    return "未知"


def collect_issues(manifest: JsonRecord) -> list[tuple[JsonRecord, JsonRecord]]:
    collected: list[tuple[dict[str, object], dict[str, str]]] = []
    for item in manifest["items"]:
        if "decision_issues" not in item:
            raise RuntimeError("manifest lacks decision_issues; rerun scan_media_manifest.py before validation.")
        for issue in item["decision_issues"]:
            # Older scans required a mutable reason in the filename.
            if issue.get("code") != "raw_pending_without_reason_token":
                collected.append((item, issue))
    return sorted(
        collected,
        key=lambda pair: (
            SEVERITY_ORDER.get(pair[1].get("severity", "INFO"), 99),
            str(pair[0].get("relative_path", "")),
            pair[1].get("code", ""),
        ),
    )


def write_report(project: Path, issues: list[tuple[JsonRecord, JsonRecord]]) -> Path:
    report = analysis_dir(project) / "media-decision-warnings.md"
    report.parent.mkdir(parents=True, exist_ok=True)

    counts = Counter(issue.get("severity", "INFO") for _, issue in issues)
    status = "通过" if not issues else "需处理"
    lines = [
        "# 素材判别校验报告",
        "",
        f"- 生成时间：{now_iso()}",
        f"- 校验结果：{status}",
        f"- ERROR：{counts.get('ERROR', 0)}",
        f"- WARNING：{counts.get('WARNING', 0)}",
        f"- INFO：{counts.get('INFO', 0)}",
        "",
        "## 规则",
        "",
        "- “低清/低分辨率”只能在短边低于 720p 时使用；短边达到 720p 或以上不能叫低清。",
        "- 不使用“低质/画质差”这类不可复核判断，必须改成具体原因。",
        "- 名字按日期、地点、事件、画面和序号排列。地点或事件缺失时，留空并分别打标签请人补。待修、待截取等原因写进标签。",
        "- 实况照片和视频同名。全景原始组只改目录名。",
        "",
    ]

    if issues:
        lines.extend(
            [
                "## 需处理项",
                "",
                "| 级别 | 文件 | 分辨率 | 问题 | 建议 |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
        for item, issue in issues:
            lines.append(
                "| {severity} | {path} | {dimensions} | {message} | {action} |".format(
                    severity=issue.get("severity", "INFO"),
                    path=item.get("relative_path"),
                    dimensions=format_dimensions(item),
                    message=issue.get("message", ""),
                    action=issue.get("action", ""),
                )
            )
        lines.append("")
    else:
        lines.extend(["## 需处理项", "", "无。", ""])

    atomic_write_text(report, "\n".join(lines), encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="校验 raw-pending、低清、低质等命名判断是否可复核")
    parser.add_argument("project_dir", help="项目文件夹路径")
    parser.add_argument("--report-only", action="store_true", help="只生成报告，即使存在 ERROR 也不返回失败")
    args = parser.parse_args()

    project = project_path(args.project_dir)
    manifest = load_manifest(project)
    issues = collect_issues(manifest)
    report = write_report(project, issues)
    errors = [issue for _, issue in issues if issue.get("severity") == "ERROR"]

    if issues:
        print(f"素材判别校验发现 {len(issues)} 项问题，报告：{report}")
        for item, issue in issues:
            print(f"[{issue.get('severity')}] {item.get('relative_path')} - {issue.get('code')}: {issue.get('message')}")
    else:
        print(f"素材判别校验通过：{report}")

    if errors and not args.report_only:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
