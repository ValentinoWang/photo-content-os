#!/usr/bin/env python3
"""Register a project media file as a reusable asset without duplicating source media."""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)
import argparse
from pathlib import Path
from typing import Literal

from intake.asset_library_index import (
    INDEX_NAME as STRUCTURED_INDEX_NAME,
    AssetIndexError,
    get_asset,
    index_update,
    load_index,
    normalize_values,
    stable_asset_id,
    upsert_asset,
)
from media import (
    directory_slug, file_sha256, media_id, media_identity, path_inside,
    project_path, relative_posix, write_text_atomic,
)


if __package__ and "." in __package__:
    from ..constants import (
        DEFAULT_INDEX_NAME,
    )
else:
    import sys as _sys
    from pathlib import Path as _Path
    _sdir = str(_Path(__file__).resolve().parents[1])
    if _sdir not in _sys.path:
        _sys.path.insert(0, _sdir)
    from constants import (
        DEFAULT_INDEX_NAME,
    )


from runtime_paths import local_media_root


def find_library_root(project: Path, value: str | None) -> Path:
    if value:
        return Path(value).expanduser().resolve()
    return local_media_root() / "library"


def resolve_media(project: Path, value: str) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = project / path
    path = path.resolve()
    try:
        path.relative_to(project)
    except ValueError as exc:
        raise RuntimeError(f"media path must be inside project: {path}") from exc
    if not path.exists():
        raise FileNotFoundError(f"media file not found: {path}")
    if not path.is_file():
        raise IsADirectoryError(f"media path is not a file: {path}")
    return path


def split_values(value: str | None) -> list[str]:
    if not value:
        return []
    separators = ["、", "，", ",", ";", "；", "|", "\n"]
    text = value
    for separator in separators:
        text = text.replace(separator, "\n")
    return [part.strip() for part in text.splitlines() if part.strip()]


def bullet_list(items: list[str], fallback: str = "待补充") -> str:
    if not items:
        return f"- {fallback}"
    return "\n".join(f"- {item}" for item in items)


def build_card(
    *,
    title: str,
    project: Path,
    media: Path,
    library_root: Path,
    category: str,
    tags: list[str],
    uses: list[str],
    cuts: list[str],
    public_status: Literal["可公开", "待确认", "私密"],
    icloud_copy: str,
    notes: str,
    standalone: bool = False,
) -> str:
    rel_media = relative_posix(media, project)
    return f"""# {title}

- 原始项目：{"未关联作品" if standalone else project.name}
- 源文件位置：{rel_media}
- 资产分类：{category}
- 公开状态：{public_status}
- iCloud 精选副本：{icloud_copy or "无 / 未登记"}

## 复用标签

{bullet_list(tags)}

## 适合用途

{bullet_list(uses)}

## 建议截取

{bullet_list(cuts)}

## 归档原则

- 源文件保留在原处，不复制到通用资产库。
- 这里保存的是复用索引；真正可直接剪辑的调色、裁切、Wink 成品副本再单独登记。
- 多重价值通过标签和用途复用，不通过到处复制源文件解决。

## 备注

{notes or "待补充"}

## 索引位置

- 资产库：{library_root}
- 索引：{DEFAULT_INDEX_NAME}
"""


def updated_markdown_index(index_path: Path, title: str, card_rel: str, tags: list[str], uses: list[str]) -> str:
    line = f"- [{title}]({card_rel})：{'; '.join(tags[:6]) or '未标注'}；用途：{'; '.join(uses[:4]) or '待补充'}"
    if index_path.exists():
        if not index_path.is_file():
            raise RuntimeError(f"Markdown index path is not a file: {index_path}")
        lines = index_path.read_text(encoding="utf-8").splitlines()
    else:
        lines = [
            "# Reusable 通用素材索引",
            "",
            "这个索引只记录可复用素材的来源和用途，不存放源文件副本。",
            "",
            "## 素材",
            "",
        ]
    link_marker = f"]({card_rel})"
    matches = [index for index, old_line in enumerate(lines) if link_marker in old_line]
    if len(matches) > 1:
        raise RuntimeError(f"Markdown index contains duplicate card links: {card_rel}")
    if matches:
        lines[matches[0]] = line
    else:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append(line)
    return "\n".join(lines).rstrip() + "\n"


def write_text_if_changed(path: Path, content: str) -> bool:
    if path.exists():
        if not path.is_file():
            raise RuntimeError(f"output path is not a file: {path}")
        if path.read_text(encoding="utf-8") == content:
            return False
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, content, random_temp=True, cleanup="error", create_parent=False)
    return True


def upsert_index(index_path: Path, title: str, card_rel: str, tags: list[str], uses: list[str]) -> None:
    write_text_if_changed(index_path, updated_markdown_index(index_path, title, card_rel, tags, uses))


def register_asset(args: argparse.Namespace, *, apply: bool = False) -> tuple[Path, Path]:
    standalone = not args.project_dir
    if standalone:
        location = Path(args.media_path).expanduser().resolve()
        project = location.parent
        media = resolve_media(project, location.name)
    else:
        project = project_path(args.project_dir)
        media = resolve_media(project, args.media_path)
    library_root = find_library_root(project, args.library_root)
    category = (args.category or "").strip() or "Reusable_通用素材"
    title = args.title.strip() if args.title else media.stem
    tags = normalize_values(split_values(args.tags))
    uses = normalize_values(split_values(args.uses))
    cuts = normalize_values(split_values(args.cuts))
    public_status = args.public_status.strip() if args.public_status else "待确认"
    notes = args.notes.strip() if args.notes else ""
    icloud_copy = args.icloud_copy.strip() if args.icloud_copy else None

    source_relative_path = relative_posix(media, project)
    structured_index_path = library_root / STRUCTURED_INDEX_NAME
    structured_index = load_index(structured_index_path)
    before = media.stat()
    if standalone:
        source = getattr(args, "source", None) or media_id(str(project))
        existing_asset = next((a for a in structured_index["assets"]
                               if a["source"] == source and a["source_project"] is None
                               and a["source_relative_path"] == source_relative_path), None)
        identity = media_identity(media, source, existing_asset["asset_id"] if existing_asset else None)
        asset_key = identity["assetId"]
        source_sha256 = identity["sha256"]
    else:
        source = project.name
        asset_key = stable_asset_id(source, source_relative_path)
        existing_asset = get_asset(structured_index, asset_key, source=source)
        if existing_asset:
            asset_key = existing_asset["asset_id"]
        source_sha256 = file_sha256(media)
    after = media.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise RuntimeError("读取时素材发生变化，请重试。")

    if existing_asset is None:
        card_rel = f"{directory_slug(category, 'category')}/asset-{asset_key}.asset.md"
    else:
        card_rel = existing_asset["card_path"]
    card_path = library_root / card_rel
    if card_path.is_symlink() or not path_inside(card_path.resolve(), library_root):
        raise AssetIndexError("invalid asset card path")
    if card_path.exists() and not card_path.is_file():
        raise AssetIndexError("asset card is not a file")
    index_path = library_root / DEFAULT_INDEX_NAME
    if index_path.is_symlink():
        raise AssetIndexError("invalid Markdown index link")

    asset = {
        "asset_id": asset_key,
        "title": title,
        "category": category,
        "card_path": card_rel,
        "source_project": None if standalone else project.name,
        "source": source,
        "source_relative_path": source_relative_path,
        "source_sha256": source_sha256,
        "source_size": after.st_size,
        "public_status": public_status,
        "tags": tags,
        "uses": uses,
        "cuts": cuts,
        "icloud_copy": icloud_copy,
        "notes": notes,
    }
    updated_index, _ = upsert_asset(
        structured_index, asset, expectedRevision=getattr(args, "expected_revision", None))

    card = build_card(
        title=title,
        project=project,
        media=media,
        library_root=library_root,
        category=category,
        tags=tags,
        uses=uses,
        cuts=cuts,
        public_status=public_status,
        icloud_copy=icloud_copy or "",
        notes=notes,
        standalone=standalone,
    )
    markdown_index = updated_markdown_index(index_path, title, card_rel, tags, uses)
    if apply:
        with index_update(structured_index_path, updated_index, expectedRevision=structured_index["revision"]):
            write_text_if_changed(card_path, card)
            write_text_if_changed(index_path, markdown_index)
    return index_path, card_path


def main() -> None:
    parser = argparse.ArgumentParser(description="登记多重价值素材到通用资产索引")
    parser.add_argument("project_dir", nargs="?", help="素材所属项目目录，单独归档时省略")
    parser.add_argument("--source", help="单独归档时的来源编号")
    parser.add_argument("--expected-revision", type=int, help="登记前读取的索引版本")
    parser.add_argument("media_path", help="项目内相对路径或绝对路径")
    parser.add_argument("--library-root", help="资产库目录，默认查找本地素材根下的 library")
    parser.add_argument("--category", default="Reusable_通用素材", help="资产分类目录，如 reusable-portraits")
    parser.add_argument("--title", help="索引标题")
    parser.add_argument("--tags", help="标签，支持用顿号/逗号/分号分隔")
    parser.add_argument("--uses", help="复用用途，支持用顿号/逗号/分号分隔")
    parser.add_argument("--cuts", help="建议截取，支持用顿号/逗号/分号分隔")
    parser.add_argument("--public-status", help="公开状态，例如 可公开 / 待确认 / 私密")
    parser.add_argument("--icloud-copy", help="已进入 icloud-selected 的副本路径")
    parser.add_argument("--notes", help="补充备注")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="写入结构化索引、Markdown 索引和资产卡片")
    mode.add_argument("--dry-run", action="store_true", help="只校验并显示计划（默认）")
    args = parser.parse_args()

    try:
        register_asset(args, apply=args.apply)
    except AssetIndexError as exc:
        parser.error(exc.message)
    except (OSError, ValueError, RuntimeError):
        parser.error("素材登记失败，请检查文件和访问权限。")
    action = "已更新" if args.apply else "计划更新"
    print(f"素材索引和卡片{action}。")


if __name__ == "__main__":
    main()
