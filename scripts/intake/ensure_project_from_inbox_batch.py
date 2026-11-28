#!/usr/bin/env python3
"""Create or resolve a formal project shell for an Inbox batch."""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)
import argparse
import json
from pathlib import Path

from intake.project_bootstrap import ensure_formal_project_for_batch

if __package__ and "." in __package__:
    from ..constants import WORKSPACE_ROOT
else:
    from constants import WORKSPACE_ROOT


SCRIPT_DIR = Path(__file__).resolve().parents[1]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch_dir", type=Path, help="inbox 下的事件批次目录")
    parser.add_argument("--workspace-root", type=Path, default=WORKSPACE_ROOT, help="本地素材根目录")
    parser.add_argument("--topic", default="", help="可选：覆盖项目剪辑目标 / 主题")
    parser.add_argument("--platform", default="", help="可选：目标平台")
    parser.add_argument("--content-type", default="", help="可选：内容类型")
    parser.add_argument("--creation-run-id", default="", help="可选：云端 creation_run_id")
    parser.add_argument("--feishu-doc-link", default="", help="可选：飞书文档链接")
    args = parser.parse_args()

    task = {
        "topic": args.topic,
        "platform": args.platform,
        "content_type": args.content_type,
        "creation_run_id": args.creation_run_id,
        "feishu_doc_link": args.feishu_doc_link,
        "batch_id": args.batch_dir.expanduser().resolve().name,
    }
    result = ensure_formal_project_for_batch(
        args.batch_dir,
        task={key: value for key, value in task.items() if value},
        workspace_root=args.workspace_root,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
