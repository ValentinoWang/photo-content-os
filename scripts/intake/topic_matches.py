#!/usr/bin/env python3
"""Trending topic snapshots, local text-based footage matching, and inbox hints."""

from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from studio.routes import RequestContext
    from studio.server import StudioApplication


import sys as _sys
from pathlib import Path as _Path

_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)

import fcntl
import json
import logging
import math
import re
import secrets
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Sequence

from atomic_write import write_json_atomic
from intake import asset_library_index, text_search
from media import stable_json_hash
from studio.desk.sessions import DeskError

_LOGGER = logging.getLogger(__name__)

BOARDS: dict[str, str] = {
    "douyin": "抖音",
    "weibo": "微博",
    "bilibili": "B 站",
    "zhihu": "知乎",
    "baidu": "百度",
    "toutiao": "头条",
}
ALLOWED_DAYS = (3, 7, 30)
RADAR_TIMEOUT_SECONDS = 20.0
_PER_LINE_LIMIT = 4
_MAX_TITLE_LEN = 80
_MAX_LINE_LEN = 200
_MAX_WANTED_LINES = 50
_TOPIC_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
_HINT_STOP_TOKENS = frozenset({
    "视频", "照片", "图片", "素材", "画面", "镜头", "拍摄", "拍的", "一段", "一个", "一些",
    "想要", "适合", "用来", "需要", "空镜", "特写", "远景", "近景", "全景", "中景",
})


class TopicError(DeskError):
    """Domain error carrying HTTP status, stable code, and safe Chinese text."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(status, code, message)
        self.message = message


def _utc_now(now: datetime | None = None) -> datetime:
    current = now if now is not None else datetime.now(timezone.utc)
    if current.tzinfo is None:
        return current.replace(tzinfo=timezone.utc)
    return current.astimezone(timezone.utc)


def _format_iso(dt: datetime) -> str:
    return _utc_now(dt).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_iso(raw: JsonValue) -> datetime:
    if not isinstance(raw, str) or not raw.strip():
        raise TopicError(503, "topics_unreadable", "主题记录有误，暂时读不到。")
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise TopicError(503, "topics_unreadable", "主题记录有误，暂时读不到。") from exc
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _reject_json_constant(_value: str) -> JsonValue:
    raise ValueError("invalid JSON constant")


def _resolve_state_dir(app: StudioApplication) -> Path:
    store = getattr(app, "store", None)
    state_dir = getattr(store, "state_dir", None)
    if state_dir is None:
        state_dir = getattr(app, "state_dir", None)
    if state_dir is None:
        raise TopicError(503, "topics_unreadable", "主题记录目录暂时读不到。")
    return Path(state_dir)


def _topics_dir(app: StudioApplication) -> Path:
    return _resolve_state_dir(app) / "topics"


def _index_path(app: StudioApplication) -> Path:
    explicit = getattr(app, "asset_index_path", None)
    if explicit is not None:
        return Path(explicit)
    return _resolve_state_dir(app) / "asset-library" / asset_library_index.INDEX_NAME


def _validate_topic_id(topic_id: JsonValue) -> str:
    if not isinstance(topic_id, str) or not _TOPIC_ID_RE.fullmatch(topic_id):
        raise TopicError(422, "invalid_topic", "主题编号格式不对，请重新打开一次。")
    return topic_id


def _topic_path(root: Path, topic_id: str) -> Path:
    return root / f"{_validate_topic_id(topic_id)}.json"


@contextmanager
def _locked(root: Path, *, create: bool = True) -> Iterator[None]:
    if not root.exists():
        if not create:
            yield
            return
        root.mkdir(parents=True, exist_ok=True)
    lock_path = root / ".lock"
    with lock_path.open("a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _validate_topic_record(raw: JsonValue, *, expected_id: str | None = None) -> JsonRecord:
    if not isinstance(raw, dict):
        raise TopicError(503, "topics_unreadable", "主题记录格式不对，暂时读不到。")
    if raw.get("schema") != 1:
        raise TopicError(503, "topics_unreadable", "主题记录版本不对，暂时读不到。")
    topic_id = raw.get("topicId")
    if not isinstance(topic_id, str) or not _TOPIC_ID_RE.fullmatch(topic_id):
        raise TopicError(503, "topics_unreadable", "主题记录编号不对，暂时读不到。")
    if expected_id is not None and topic_id != expected_id:
        raise TopicError(503, "topics_unreadable", "主题记录编号对不上，暂时读不到。")
    title = raw.get("title")
    if not isinstance(title, str) or not title.strip():
        raise TopicError(503, "topics_unreadable", "主题记录缺少标题，暂时读不到。")
    wanted = raw.get("wanted")
    if not isinstance(wanted, list) or not all(isinstance(line, str) for line in wanted):
        raise TopicError(503, "topics_unreadable", "主题记录里的画面清单读不到。")
    source = raw.get("source")
    if source is not None and not isinstance(source, dict):
        raise TopicError(503, "topics_unreadable", "主题记录里的榜单来源读不到。")
    _parse_iso(raw.get("createdAt"))
    _parse_iso(raw.get("expiresAt"))
    hidden = raw.get("hidden", False)
    if not isinstance(hidden, bool):
        raise TopicError(503, "topics_unreadable", "主题记录状态读不到。")
    reshoot = raw.get("reshoot", [])
    if not isinstance(reshoot, list) or not all(isinstance(item, str) for item in reshoot):
        raise TopicError(503, "topics_unreadable", "主题记录里的补拍清单读不到。")
    takes = raw.get("takes", [])
    if not isinstance(takes, list) or not all(isinstance(item, dict) for item in takes):
        raise TopicError(503, "topics_unreadable", "主题记录里的选用记录读不到。")
    revision = raw.get("revision")
    if type(revision) is not int or revision < 1:
        raise TopicError(503, "topics_unreadable", "主题记录版本读不到。")
    request_key = raw.get("requestKey")
    if request_key is not None and not isinstance(request_key, str):
        raise TopicError(503, "topics_unreadable", "主题记录的请求编号读不到。")
    request_digest = raw.get("requestDigest")
    if request_digest is not None and not isinstance(request_digest, str):
        raise TopicError(503, "topics_unreadable", "主题记录的请求校验读不到。")
    record = {
        "schema": 1,
        "topicId": topic_id,
        "title": title,
        "wanted": list(wanted),
        "source": dict(source) if source is not None else None,
        "createdAt": raw["createdAt"],
        "expiresAt": raw["expiresAt"],
        "hidden": hidden,
        "reshoot": list(reshoot),
        "takes": [dict(t) for t in takes],
        "revision": revision,
    }
    if request_key is not None:
        record["requestKey"] = request_key
    if request_digest is not None:
        record["requestDigest"] = request_digest
    return record


def _read_topic_file(path: Path, *, expected_id: str | None = None) -> JsonRecord:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise TopicError(404, "topic_not_found", "没找到这个主题，可能已经被删掉了。") from exc
    except OSError as exc:
        raise TopicError(503, "topics_unreadable", "主题记录暂时读不到。") from exc
    try:
        raw = json.loads(text, parse_constant=_reject_json_constant)
    except (ValueError, UnicodeError) as exc:
        raise TopicError(503, "topics_unreadable", "主题记录损坏了，暂时读不到。") from exc
    return _validate_topic_record(raw, expected_id=expected_id)


def _write_topic_file(path: Path, topic: JsonRecord) -> None:
    try:
        write_json_atomic(
            path,
            topic,
            indent=2,
            trailing_newline=True,
            fsync=True,
            cleanup="error",
            random_temp=True,
        )
    except OSError as exc:
        raise TopicError(503, "topics_unreadable", "主题暂时保存不上，请稍后再试。") from exc


def _load_all_topics(root: Path, *, skip_corrupt: bool = False) -> list[JsonRecord]:
    if not root.exists():
        return []
    try:
        paths = sorted(root.glob("*.json"))
    except OSError as exc:
        raise TopicError(503, "topics_unreadable", "主题目录暂时读不到。") from exc
    topics: list[JsonRecord] = []
    for path in paths:
        if path.name.startswith("."):
            continue
        try:
            topics.append(_read_topic_file(path, expected_id=path.stem))
        except TopicError:
            if skip_corrupt:
                _LOGGER.warning("跳过损坏的主题文件 %s", path.name)
                continue
            raise
    return topics


def _load_index(app: StudioApplication) -> JsonRecord:
    path = _index_path(app)
    if not path.exists():
        return asset_library_index.empty_index()
    try:
        return asset_library_index.load_index(path)
    except FileNotFoundError:
        return asset_library_index.empty_index()
    except (asset_library_index.AssetIndexError, OSError, ValueError, TypeError) as exc:
        raise TopicError(503, "topics_unreadable", "素材索引暂时读不到，先没法配素材。") from exc


def _is_expired(topic: JsonRecord, now: datetime) -> bool:
    return _parse_iso(topic["expiresAt"]) <= now


def _days_left(topic: JsonRecord, now: datetime) -> int:
    remaining = (_parse_iso(topic["expiresAt"]) - now).total_seconds()
    if remaining <= 0:
        return 0
    return max(1, math.ceil(remaining / 86400.0))


def _topic_label(topic: JsonRecord) -> str:
    source = topic.get("source")
    if isinstance(source, dict):
        board_label = str(source.get("label") or "").strip()
        if not board_label:
            platform = source.get("platform")
            if isinstance(platform, str) and platform in BOARDS:
                board_label = BOARDS[platform]
        rank = source.get("rank")
        if board_label and type(rank) is int and rank >= 1:
            if board_label.endswith(("热榜", "热门", "热点")):
                return f"{board_label}第 {rank} 名"
            return f"{board_label}热榜第 {rank} 名"
        if board_label:
            return board_label
        return "热榜"
    return "手写"


def _normalize_wanted(wanted: JsonValue) -> list[str]:
    if isinstance(wanted, str):
        raw_lines: Sequence[JsonValue] = wanted.splitlines()
    elif isinstance(wanted, list):
        raw_lines = wanted
    else:
        raise TopicError(422, "invalid_topic", "想要的画面请按一行一条填写。")
    lines: list[str] = []
    for item in raw_lines:
        if not isinstance(item, str):
            raise TopicError(422, "invalid_topic", "想要的画面每一行都得是文字。")
        cleaned = item.strip()
        if not cleaned:
            continue
        if len(cleaned) > _MAX_LINE_LEN:
            raise TopicError(422, "invalid_topic", "单行画面描述太长了，请精简到 200 字以内。")
        lines.append(cleaned)
    if len(lines) > _MAX_WANTED_LINES:
        raise TopicError(422, "invalid_topic", "想要的画面最多写 50 行。")
    return lines


def _normalize_days(days: JsonValue, *, default: int | None = None) -> int:
    if days is None and default is not None:
        return default
    if type(days) is not int or days not in ALLOWED_DAYS:
        raise TopicError(422, "invalid_topic", "有效期只能选 3 天、7 天或 30 天。")
    return days


def _normalize_source(source: JsonValue) -> JsonRecord | None:
    if source is None:
        return None
    if not isinstance(source, dict):
        raise TopicError(422, "invalid_topic", "热榜来源格式不对，请重新挑选。")
    platform = source.get("platform")
    if platform is not None:
        if not isinstance(platform, str) or platform not in BOARDS:
            raise TopicError(422, "invalid_topic", "不支持这个热榜来源，请从六个榜里选一个。")
    title = source.get("title")
    if not isinstance(title, str) or not title.strip():
        raise TopicError(422, "invalid_topic", "热榜来源缺少标题，请重新挑选。")
    rank = source.get("rank")
    if rank is not None and (type(rank) is not int or rank < 1):
        raise TopicError(422, "invalid_topic", "热榜名次格式不对，请重新挑选。")
    label = str(source.get("label") or (BOARDS[platform] if platform else "")).strip()
    heat = source.get("heat")
    if isinstance(heat, bool):
        heat = None
    elif heat is not None and not isinstance(heat, (int, float, str)):
        heat = str(heat)
    url = source.get("url")
    if url is not None and not isinstance(url, str):
        raise TopicError(422, "invalid_topic", "热榜链接格式不对。")
    fetched_at = source.get("fetchedAt")
    if fetched_at is not None and not isinstance(fetched_at, str):
        raise TopicError(422, "invalid_topic", "热榜时间格式不对。")
    return {
        "platform": platform,
        "label": label,
        "rank": rank,
        "title": title.strip(),
        "heat": heat,
        "url": url,
        "fetchedAt": fetched_at,
    }


def _envelope_is_handler_missing(payload: JsonValue) -> bool:
    if not isinstance(payload, dict):
        return False
    if payload.get("code") == "handler_missing":
        return True
    err = payload.get("error")
    if isinstance(err, dict):
        if err.get("code") == "handler_missing" or err.get("reason") == "handler_missing":
            return True
    elif isinstance(err, str) and "handler_missing" in err:
        return True
    return False


def _is_missing_mediapilot_module(stderr: str) -> bool:
    lower = stderr.lower()
    return "no module named" in lower and "mediapilot" in lower


def _parse_json_dict(text: str) -> JsonRecord | None:
    stripped = (text or "").strip()
    if not stripped:
        return None
    try:
        parsed = json.loads(stripped, parse_constant=_reject_json_constant)
    except (ValueError, UnicodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def read_board(
    platform: str,
    *,
    timeout: float = RADAR_TIMEOUT_SECONDS,
    command: Sequence[str] | None = None,
) -> JsonRecord:
    """Fetch one trending board through the installed mediapilot CLI envelope."""
    if not isinstance(platform, str) or platform not in BOARDS:
        raise TopicError(422, "invalid_topic", "不支持这个热榜，请从六个榜里选一个。")
    base = list(command) if command is not None else [sys.executable, "-m", "mediapilot.cli"]
    argv = [*base, "radar", "hot", "--input", json.dumps({"platform": platform}, ensure_ascii=False)]
    try:
        proc = subprocess.run(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise TopicError(503, "radar_missing", "还没装热榜能力，可以先手写一个主题。") from exc
    except subprocess.TimeoutExpired as exc:
        raise TopicError(503, "radar_offline", "读热榜超时了，可以先手写一个主题。") from exc
    except OSError as exc:
        raise TopicError(503, "radar_offline", "热榜暂时连不上，可以先手写一个主题。") from exc

    parsed = _parse_json_dict(proc.stdout)
    if proc.returncode != 0:
        if _envelope_is_handler_missing(parsed) or proc.returncode == 2 or _is_missing_mediapilot_module(proc.stderr or ""):
            raise TopicError(503, "radar_missing", "还没装热榜能力，可以先手写一个主题。")
        raise TopicError(503, "radar_offline", "热榜暂时读不到，可以先手写一个主题。")

    if parsed is None:
        raise TopicError(503, "radar_offline", "热榜回复格式不对，可以先手写一个主题。")

    if parsed.get("ok") is False:
        if _envelope_is_handler_missing(parsed):
            raise TopicError(503, "radar_missing", "还没装热榜能力，可以先手写一个主题。")
        raise TopicError(503, "radar_offline", "热榜暂时读不到，可以先手写一个主题。")

    if parsed.get("ok") is not True:
        raise TopicError(503, "radar_offline", "热榜回复格式不对，可以先手写一个主题。")

    data = parsed.get("data")
    board = data.get("board") if isinstance(data, dict) else None
    raw_items = board.get("items") if isinstance(board, dict) else None
    if not isinstance(raw_items, list):
        raise TopicError(503, "radar_offline", "热榜回复里没有条目，可以先手写一个主题。")

    items: list[JsonRecord] = []
    for idx, entry in enumerate(raw_items, start=1):
        if not isinstance(entry, dict):
            raise TopicError(503, "radar_offline", "热榜条目格式不对，可以先手写一个主题。")
        raw_rank = entry.get("rank")
        rank = raw_rank if (type(raw_rank) is int and raw_rank >= 1) else idx
        raw_title = entry.get("title")
        if not isinstance(raw_title, str) or not raw_title.strip():
            raise TopicError(503, "radar_offline", "热榜条目缺少标题，可以先手写一个主题。")
        item_id = entry.get("itemId") or entry.get("id") or f"{platform}-{rank}"
        heat = entry.get("heat")
        if isinstance(heat, bool):
            heat = None
        item: JsonRecord = {
            "itemId": str(item_id),
            "rank": rank,
            "title": raw_title.strip(),
            "heat": heat,
        }
        url = entry.get("url")
        if isinstance(url, str) and url.strip():
            item["url"] = url.strip()
        items.append(item)

    fetched_at = board.get("fetchedAt") or (data.get("fetchedAt") if isinstance(data, dict) else None) or _format_iso(_utc_now())
    return {
        "platform": platform,
        "label": BOARDS[platform],
        "fetchedAt": str(fetched_at),
        "stale": bool(board.get("stale", False)),
        "items": items,
    }


def save_topic(
    app: StudioApplication,
    *,
    title: str,
    wanted: Sequence[str] | str,
    days: int,
    source: JsonRecord | None = None,
    key: str | None = None,
    now: datetime | None = None,
) -> JsonRecord:
    """Persist a new topic record with an immutable snapshot of its board source."""
    if not isinstance(title, str) or not title.strip():
        raise TopicError(422, "invalid_topic", "请先写个主题名。")
    clean_title = title.strip()
    if len(clean_title) > _MAX_TITLE_LEN:
        raise TopicError(422, "invalid_topic", "主题名太长了，请精简到 80 字以内。")
    clean_wanted = _normalize_wanted(wanted)
    clean_days = _normalize_days(days)
    clean_source = _normalize_source(source)
    clean_key: str | None = None
    request_digest: str | None = None
    if key is not None:
        if not isinstance(key, str) or not key.strip():
            raise TopicError(422, "invalid_topic", "请求编号格式不对，请重试一次。")
        clean_key = key.strip()
        request_digest = stable_json_hash({
            "title": clean_title,
            "wanted": clean_wanted,
            "days": clean_days,
            "source": clean_source,
        })

    current = _utc_now(now)
    expires = current + timedelta(days=clean_days)
    root = _topics_dir(app)
    with _locked(root, create=True):
        if clean_key is not None:
            for existing in _load_all_topics(root):
                if existing.get("requestKey") == clean_key:
                    if existing.get("requestDigest") == request_digest:
                        return existing
                    raise TopicError(409, "key_conflict", "这个请求编号已经用于另一个主题了，请换一个再试。")
        topic_id = secrets.token_hex(8)
        while _topic_path(root, topic_id).exists():
            topic_id = secrets.token_hex(8)
        topic: JsonRecord = {
            "schema": 1,
            "topicId": topic_id,
            "title": clean_title,
            "wanted": clean_wanted,
            "source": clean_source,
            "createdAt": _format_iso(current),
            "expiresAt": _format_iso(expires),
            "hidden": False,
            "reshoot": [],
            "takes": [],
            "revision": 1,
        }
        if clean_key is not None:
            topic["requestKey"] = clean_key
            topic["requestDigest"] = request_digest
        _write_topic_file(_topic_path(root, topic_id), topic)
    return topic


def match_topic(
    app: StudioApplication,
    topic: JsonRecord | str,
    *,
    index: JsonRecord | None = None,
    line_cache: dict[str, list[JsonRecord]] | None = None,
    validated: bool = False,
) -> JsonRecord:
    """Match a topic's wanted lines against stored text only (zero model calls)."""
    if isinstance(topic, str):
        root = _topics_dir(app)
        with _locked(root, create=False):
            record = _read_topic_file(_topic_path(root, topic), expected_id=topic)
    elif isinstance(topic, dict):
        record = topic if validated else _validate_topic_record(topic)
    else:
        raise TopicError(422, "invalid_topic", "主题格式不对。")

    loaded_index = index if index is not None else _load_index(app)
    has_assets = bool(loaded_index.get("assets"))

    segments: list[JsonRecord] = []
    lacking: list[str] = []
    seen: set[tuple[str, int, int | None, int | None]] = set()

    for line in record["wanted"]:
        query = line.strip()
        if not query:
            continue
        if not has_assets:
            lacking.append(query)
            continue
        if line_cache is not None and query in line_cache:
            line_hits = line_cache[query]
        else:
            try:
                result = text_search.find_segments(
                    loaded_index,
                    query,
                    limit=_PER_LINE_LIMIT,
                    whole=True,
                )
            except text_search.InvalidFilter as exc:
                raise TopicError(422, "invalid_topic", "这一行画面描述没法拿来找素材，请换个说法。") from exc
            line_hits = list(result.get("segments", []))
            if line_cache is not None:
                line_cache[query] = line_hits
        if not line_hits:
            lacking.append(query)
            continue
        for hit in line_hits:
            key = (hit["assetId"], hit["version"], hit.get("startMs"), hit.get("endMs"))
            if key in seen:
                continue
            seen.add(key)
            segments.append({
                "assetId": hit["assetId"],
                "version": hit["version"],
                "title": hit.get("title") or "未命名素材",
                "frame": hit.get("frame") or text_search._frame_url(hit["assetId"], hit["version"]),
                "startMs": hit.get("startMs"),
                "endMs": hit.get("endMs"),
                "text": hit.get("引用") or hit.get("reason") or "",
                "for": query,
            })

    return {"segments": segments, "lacking": lacking}


def _topic_card(topic: JsonRecord, match_result: JsonRecord, now: datetime) -> JsonRecord:
    segments = match_result["segments"]
    first_frame = segments[0].get("frame") if segments else None
    return {
        "topicId": topic["topicId"],
        "title": topic["title"],
        "label": _topic_label(topic),
        "daysLeft": _days_left(topic, now),
        "usable": len(segments),
        "missing": len(match_result["lacking"]),
        "frame": first_frame or None,
    }


def _list_revision(topics: list[JsonRecord]) -> str:
    summary = [(t["topicId"], t["revision"], t["hidden"], t["expiresAt"]) for t in sorted(topics, key=lambda x: x["topicId"])]
    return stable_json_hash(summary)[:16]


def _check_revision(expected: JsonValue, actual: JsonValue) -> None:
    if expected is None:
        return
    if str(expected) != str(actual):
        raise TopicError(409, "stale_revision", "这个主题刚被改过，请刷新后再试。")


def _album_item_texts(albums: Sequence[JsonRecord]) -> list[str]:
    texts: list[str] = []
    for album in albums:
        if not isinstance(album, dict):
            continue
        album_context = " ".join(
            str(album.get(k) or "")
            for k in ("place", "memo", "archiveDir", "sampleName", "title", "facts", "text")
        )
        found_item = False
        scenes = album.get("scenes")
        if isinstance(scenes, list):
            for scene in scenes:
                if not isinstance(scene, dict):
                    continue
                scene_name = str(scene.get("name") or "")
                items = scene.get("items")
                if isinstance(items, list) and items:
                    for item in items:
                        if not isinstance(item, dict):
                            continue
                        found_item = True
                        tags = item.get("tags")
                        tag_text = " ".join(
                            (t["value"] if isinstance(t, dict) else str(t))
                            for t in (tags if isinstance(tags, list) else [])
                            if t
                        )
                        parts = [
                            album_context,
                            scene_name,
                            str(item.get("what") or ""),
                            str(item.get("title") or ""),
                            str(item.get("place") or ""),
                            str(item.get("scene") or ""),
                            str(item.get("fileName") or ""),
                            str(item.get("facts") or ""),
                            str(item.get("text") or ""),
                            tag_text,
                        ]
                        texts.append(" ".join(p for p in parts if p))
                elif scene_name:
                    found_item = True
                    texts.append(f"{album_context} {scene_name}".strip())
        direct_items = album.get("items")
        if isinstance(direct_items, list):
            for item in direct_items:
                if not isinstance(item, dict):
                    continue
                found_item = True
                tags = item.get("tags")
                tag_text = " ".join(
                    (t["value"] if isinstance(t, dict) else str(t))
                    for t in (tags if isinstance(tags, list) else [])
                    if t
                )
                parts = [
                    album_context,
                    str(item.get("what") or ""),
                    str(item.get("title") or ""),
                    str(item.get("place") or ""),
                    str(item.get("scene") or ""),
                    str(item.get("fileName") or ""),
                    str(item.get("facts") or ""),
                    str(item.get("text") or ""),
                    tag_text,
                ]
                texts.append(" ".join(p for p in parts if p))
        if not found_item:
            tags = album.get("tags")
            tag_text = " ".join(
                (t["value"] if isinstance(t, dict) else str(t))
                for t in (tags if isinstance(tags, list) else [])
                if t
            )
            combined = f"{album_context} {tag_text}".strip()
            if combined:
                texts.append(combined)
    return texts


def _extract_hint_terms(phrase: str, synonyms: dict[str, tuple[str, ...]]) -> list[tuple[str, ...]]:
    norm_phrase = text_search._normal(phrase)
    tokens: list[str] = []
    for raw_word in text_search._words(phrase):
        word = raw_word.strip("，。！？、；：,.!?;:()（）[]【】\"'")
        if len(word) >= 2 and word not in _HINT_STOP_TOKENS:
            tokens.append(word)
    groups: list[tuple[str, ...]] = []
    seen_groups: set[tuple[str, ...]] = set()
    for token in tokens:
        group = synonyms.get(token, (token,))
        if group not in seen_groups:
            seen_groups.add(group)
            groups.append(group)
    # Also pick up synonym words embedded inside an unspaced Chinese phrase.
    for key, group in synonyms.items():
        if len(key) >= 2 and key in norm_phrase and group not in seen_groups:
            seen_groups.add(group)
            groups.append(group)
    if not groups and len(norm_phrase.strip()) >= 2:
        groups.append((norm_phrase.strip(),))
    return groups


def _item_matches_phrase(item_norm: str, item_words: list[str], phrase_norm: str, groups: list[tuple[str, ...]]) -> bool:
    for group in groups:
        if any(term in item_norm for term in group if len(term) >= 2):
            return True
    for raw in item_words:
        token = raw.strip("，。！？、；：,.!?;:()（）[]【】\"'")
        if len(token) >= 2 and token not in _HINT_STOP_TOKENS and token in phrase_norm:
            return True
    return False


def topic_hint(
    albums: Sequence[JsonRecord],
    *,
    app: StudioApplication | None = None,
    state_dir: Path | str | None = None,
    now: datetime | None = None,
) -> JsonRecord | None:
    """Return the active topic matching the most album items, or None."""
    if not albums:
        return None
    if state_dir is not None:
        root = Path(state_dir) / "topics"
    elif app is not None:
        root = _topics_dir(app)
    else:
        return None
    if not root.exists():
        return None
    try:
        with _locked(root, create=False):
            topics = _load_all_topics(root, skip_corrupt=True)
    except TopicError:
        return None

    current = _utc_now(now)
    active = [t for t in topics if not t["hidden"] and not _is_expired(t, current)]
    if not active:
        return None

    item_texts = _album_item_texts(albums)
    if not item_texts:
        return None

    try:
        synonyms = text_search._synonyms()
    except (OSError, ValueError, KeyError):
        synonyms = {}

    prepared_items = [(text_search._normal(txt), text_search._words(txt)) for txt in item_texts]

    best: tuple[int, str, JsonRecord] | None = None
    for topic in active:
        phrases = topic["wanted"] if topic["wanted"] else [topic["title"]]
        prepared_phrases = [
            (text_search._normal(p), _extract_hint_terms(p, synonyms))
            for p in phrases
            if isinstance(p, str) and p.strip()
        ]
        if not prepared_phrases:
            continue
        count = 0
        for item_norm, item_words in prepared_items:
            if any(_item_matches_phrase(item_norm, item_words, p_norm, groups) for p_norm, groups in prepared_phrases):
                count += 1
        if count > 0:
            candidate = (count, topic["createdAt"], topic)
            if best is None or (candidate[0], candidate[1]) > (best[0], best[1]):
                best = candidate

    if best is None:
        return None
    count, _, winner = best
    return {
        "title": winner["title"],
        "topicId": winner["topicId"],
        "count": count,
    }


def topic_refs(app: StudioApplication, project_id: str) -> list[JsonRecord]:
    """Return recorded topic segment references belonging to project_id."""
    if not isinstance(project_id, str) or not project_id:
        return []
    root = _topics_dir(app)
    with _locked(root, create=False):
        topics = _load_all_topics(root)
    refs: list[JsonRecord] = []
    for topic in sorted(topics, key=lambda item: (item["createdAt"], item["topicId"])):
        for take in topic.get("takes", []):
            if take.get("projectId") == project_id and isinstance(take.get("assetId"), str):
                refs.append({
                    "topicId": topic["topicId"],
                    "title": topic["title"],
                    "assetId": take["assetId"],
                    "startMs": take.get("startMs"),
                    "endMs": take.get("endMs"),
                })
    return refs


def footage_boot(app: StudioApplication) -> None:
    """Attach the inbox topic hint provider without blocking startup or raising."""
    try:
        app.topic_hint_provider = lambda albums: topic_hint(albums, app=app)
    except Exception:
        _LOGGER.warning("热榜主题提示挂接失败", exc_info=True)


def _update_topic(
    app: StudioApplication,
    topic_id: str,
    mutator,
    *,
    expected_revision: JsonValue = None,
) -> JsonRecord:
    root = _topics_dir(app)
    with _locked(root, create=False):
        path = _topic_path(root, topic_id)
        topic = _read_topic_file(path, expected_id=topic_id)
        _check_revision(expected_revision, topic["revision"])
        updated = mutator(topic)
        updated["revision"] = topic["revision"] + 1
        _write_topic_file(path, updated)
    return updated


def _normalize_take(raw: JsonValue) -> JsonRecord:
    if not isinstance(raw, dict):
        raise TopicError(422, "invalid_topic", "选用记录格式不对。")
    asset_id = raw.get("assetId")
    if not isinstance(asset_id, str) or not asset_id.strip():
        raise TopicError(422, "invalid_topic", "选用记录缺少素材编号。")
    start_ms = raw.get("startMs")
    end_ms = raw.get("endMs")
    if start_ms is not None and (type(start_ms) is not int or start_ms < 0):
        raise TopicError(422, "invalid_topic", "开始时间格式不对。")
    if end_ms is not None and (type(end_ms) is not int or end_ms < 0):
        raise TopicError(422, "invalid_topic", "结束时间格式不对。")
    if start_ms is not None and end_ms is not None and end_ms <= start_ms:
        raise TopicError(422, "invalid_topic", "结束时间要晚于开始时间。")
    project_id = raw.get("projectId")
    if project_id is not None and not isinstance(project_id, str):
        raise TopicError(422, "invalid_topic", "作品编号格式不对。")
    receipt_id = raw.get("receiptId")
    if receipt_id is not None and not isinstance(receipt_id, str):
        raise TopicError(422, "invalid_topic", "回执编号格式不对。")
    return {
        "assetId": asset_id.strip(),
        "startMs": start_ms,
        "endMs": end_ms,
        "projectId": project_id,
        "receiptId": receipt_id,
    }


def _handle_topic(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    app = ctx.app
    now = _utc_now()
    try:
        if op == "topics.board":
            data = read_board(value["platform"])
            return 200, {"ok": True, "data": data}

        if op == "topics.list":
            root = _topics_dir(app)
            with _locked(root, create=False):
                topics = _load_all_topics(root)
            index = _load_index(app)
            line_cache: dict[str, list[JsonRecord]] = {}
            active: list[JsonRecord] = []
            expired: list[JsonRecord] = []
            ordered = sorted(topics, key=lambda item: (item["createdAt"], item["topicId"]), reverse=True)
            for topic in ordered:
                if topic["hidden"]:
                    continue
                matched = match_topic(app, topic, index=index, line_cache=line_cache, validated=True)
                card = _topic_card(topic, matched, now)
                if _is_expired(topic, now):
                    expired.append(card)
                else:
                    active.append(card)
            return 200, {
                "ok": True,
                "data": {"active": active, "expired": expired, "revision": _list_revision(topics)},
            }

        if op == "topics.show":
            topic_id = _validate_topic_id(value["topicId"])
            root = _topics_dir(app)
            with _locked(root, create=False):
                topic = _read_topic_file(_topic_path(root, topic_id), expected_id=topic_id)
            matched = match_topic(app, topic)
            card = _topic_card(topic, matched, now)
            return 200, {
                "ok": True,
                "data": {
                    **card,
                    "wanted": list(topic["wanted"]),
                    "segments": matched["segments"],
                    "lacking": matched["lacking"],
                    "reshoot": list(topic["reshoot"]),
                    "takes": [dict(t) for t in topic["takes"]],
                    "source": dict(topic["source"]) if topic["source"] is not None else None,
                    "createdAt": topic["createdAt"],
                    "expiresAt": topic["expiresAt"],
                    "hidden": topic["hidden"],
                    "revision": topic["revision"],
                },
            }

        if op == "topics.add":
            topic = save_topic(
                app,
                title=value["title"],
                wanted=value["wanted"],
                days=value["days"],
                source=value.get("source"),
                key=value.get("key"),
                now=now,
            )
            matched = match_topic(app, topic)
            card = _topic_card(topic, matched, now)
            return 200, {
                "ok": True,
                "data": {
                    **card,
                    "source": dict(topic["source"]) if topic["source"] is not None else None,
                    "createdAt": topic["createdAt"],
                    "expiresAt": topic["expiresAt"],
                    "revision": topic["revision"],
                },
            }

        if op == "topics.extend":
            topic_id = _validate_topic_id(value["topicId"])
            days = _normalize_days(value.get("days"), default=7)

            def _extend(topic: JsonRecord) -> JsonRecord:
                base = max(now, _parse_iso(topic["expiresAt"]))
                topic["expiresAt"] = _format_iso(base + timedelta(days=days))
                return topic

            updated = _update_topic(app, topic_id, _extend, expected_revision=value.get("revision"))
            card = _topic_card(updated, match_topic(app, updated), now)
            return 200, {
                "ok": True,
                "data": {**card, "expiresAt": updated["expiresAt"], "revision": updated["revision"]},
            }

        if op == "topics.hide":
            topic_id = _validate_topic_id(value["topicId"])

            def _hide(topic: JsonRecord) -> JsonRecord:
                topic["hidden"] = True
                return topic

            updated = _update_topic(app, topic_id, _hide, expected_revision=value.get("revision"))
            card = _topic_card(updated, match_topic(app, updated), now)
            return 200, {
                "ok": True,
                "data": {**card, "hidden": True, "revision": updated["revision"]},
            }

        if op == "topics.remove":
            topic_id = _validate_topic_id(value["topicId"])
            root = _topics_dir(app)
            with _locked(root, create=False):
                path = _topic_path(root, topic_id)
                topic = _read_topic_file(path, expected_id=topic_id)
                _check_revision(value.get("revision"), topic["revision"])
                try:
                    path.unlink()
                except FileNotFoundError as exc:
                    raise TopicError(404, "topic_not_found", "没找到这个主题，可能已经被删掉了。") from exc
                except OSError as exc:
                    raise TopicError(503, "topics_unreadable", "主题暂时删不掉，请稍后再试。") from exc
            return 200, {"ok": True, "data": {"removed": True}}

        if op == "topics.mark":
            topic_id = _validate_topic_id(value["topicId"])
            has_reshoot = "line" in value or "on" in value
            has_take = "take" in value
            if has_reshoot == has_take:
                raise TopicError(422, "invalid_topic", "请二选一：记补拍，或记一次放进作品。")
            if has_reshoot:
                line = value.get("line")
                on = value.get("on")
                if not isinstance(line, str) or not line.strip() or not isinstance(on, bool):
                    raise TopicError(422, "invalid_topic", "补拍记录格式不对，请重新试一次。")
                clean_line = line.strip()

                def _mark_reshoot(topic: JsonRecord) -> JsonRecord:
                    reshoot = [x for x in topic["reshoot"] if x != clean_line]
                    if on:
                        reshoot.append(clean_line)
                    topic["reshoot"] = reshoot
                    return topic

                updated = _update_topic(app, topic_id, _mark_reshoot, expected_revision=value.get("revision"))
            else:
                take = _normalize_take(value["take"])

                def _mark_take(topic: JsonRecord) -> JsonRecord:
                    if take not in topic["takes"]:
                        topic["takes"] = [*topic["takes"], take]
                    return topic

                updated = _update_topic(app, topic_id, _mark_take, expected_revision=value.get("revision"))

            card = _topic_card(updated, match_topic(app, updated), now)
            return 200, {
                "ok": True,
                "data": {
                    **card,
                    "reshoot": list(updated["reshoot"]),
                    "takes": [dict(t) for t in updated["takes"]],
                    "revision": updated["revision"],
                },
            }

        return 404, {"ok": False, "error": {"code": "route_not_found", "message": "接口不存在"}}
    except TopicError as exc:
        return exc.status, {"ok": False, "error": {"code": exc.code, "message": exc.message}}


def footage_bindings():
    """Register trending topic actions."""
    text = {"type": "string", "minLength": 1, "maxLength": 256}
    nullable_text = {"type": ["string", "null"]}
    integer = {"type": "integer", "minimum": 0}
    revision = {"type": ["integer", "string"]}
    failure = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}

    def ok(*names: str) -> JsonRecord:
        return {
            "type": "object",
            "required": ["ok", "data"],
            "properties": {"ok": {"const": True}, "data": {"type": "object", "required": list(names)}},
        }

    err_responses = {code: failure for code in ("400", "403", "404", "409", "422", "428", "503")}
    source_schema = {
        "type": ["object", "null"],
        "additionalProperties": False,
        "properties": {
            "platform": nullable_text,
            "label": {"type": ["string", "null"]},
            "rank": {"type": ["integer", "null"], "minimum": 1},
            "title": text,
            "heat": {"type": ["integer", "number", "string", "null"]},
            "url": nullable_text,
            "fetchedAt": nullable_text,
        },
    }
    take_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["assetId"],
        "properties": {
            "assetId": text,
            "startMs": {"type": ["integer", "null"], "minimum": 0},
            "endMs": {"type": ["integer", "null"], "minimum": 0},
            "projectId": nullable_text,
            "receiptId": nullable_text,
        },
    }

    yield {
        "op": "topics.list",
        "command": "topics list",
        "authorization": "agent",
        "readOnly": True,
        "cost": False,
        "stoppable": False,
        "resumable": True,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "key": {"type": "string", "minLength": 1, "maxLength": 200},
                "revision": revision,
            },
        },
        "responses": {"200": ok("active", "expired", "revision"), **err_responses},
    }, _handle_topic

    yield {
        "op": "topics.show",
        "command": "topics show",
        "authorization": "agent",
        "readOnly": True,
        "cost": False,
        "stoppable": False,
        "resumable": True,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["topicId"],
            "properties": {
                "topicId": text,
                "key": {"type": "string", "minLength": 1, "maxLength": 200},
                "revision": revision,
            },
        },
        "responses": {
            "200": ok("topicId", "title", "label", "daysLeft", "usable", "missing", "frame", "wanted", "segments", "lacking", "reshoot", "takes"),
            **err_responses,
        },
    }, _handle_topic

    yield {
        "op": "topics.board",
        "authorization": "agent",
        "readOnly": True,
        "cost": False,
        "stoppable": False,
        "resumable": True,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["platform"],
            "properties": {
                "platform": text,
                "key": {"type": "string", "minLength": 1, "maxLength": 200},
                "revision": revision,
            },
        },
        "responses": {"200": ok("platform", "label", "fetchedAt", "stale", "items"), **err_responses},
    }, _handle_topic

    yield {
        "op": "topics.add",
        "command": "topics add",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": True,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["title", "wanted", "days", "key"],
            "properties": {
                "title": {"type": "string", "minLength": 1, "maxLength": _MAX_TITLE_LEN},
                "wanted": {
                    "type": "array",
                    "maxItems": _MAX_WANTED_LINES,
                    "items": {"type": "string", "maxLength": _MAX_LINE_LEN},
                },
                "days": {"type": "integer", "enum": list(ALLOWED_DAYS)},
                "source": source_schema,
                "key": {"type": "string", "minLength": 1, "maxLength": 200},
                "revision": revision,
            },
        },
        "responses": {"200": ok("topicId", "title", "label", "daysLeft", "usable", "missing", "frame"), **err_responses},
    }, _handle_topic

    yield {
        "op": "topics.extend",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": True,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["topicId"],
            "properties": {
                "topicId": text,
                "days": {"type": "integer", "enum": list(ALLOWED_DAYS)},
                "key": {"type": "string", "minLength": 1, "maxLength": 200},
                "revision": revision,
            },
        },
        "responses": {"200": ok("topicId", "title", "label", "daysLeft", "usable", "missing", "frame"), **err_responses},
    }, _handle_topic

    yield {
        "op": "topics.hide",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": True,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["topicId"],
            "properties": {
                "topicId": text,
                "key": {"type": "string", "minLength": 1, "maxLength": 200},
                "revision": revision,
            },
        },
        "responses": {"200": ok("topicId", "title", "label", "daysLeft", "usable", "missing", "frame"), **err_responses},
    }, _handle_topic

    yield {
        "op": "topics.remove",
        "authorization": "approval",
        "cost": False,
        "stoppable": False,
        "resumable": True,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["topicId"],
            "properties": {
                "topicId": text,
                "key": {"type": "string", "minLength": 1, "maxLength": 200},
                "revision": revision,
            },
        },
        "responses": {"200": ok("removed"), **err_responses},
    }, _handle_topic

    yield {
        "op": "topics.mark",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": True,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["topicId"],
            "properties": {
                "topicId": text,
                "line": {"type": "string", "minLength": 1, "maxLength": _MAX_LINE_LEN},
                "on": {"type": "boolean"},
                "take": take_schema,
                "key": {"type": "string", "minLength": 1, "maxLength": 200},
                "revision": revision,
            },
        },
        "responses": {"200": ok("topicId", "title", "label", "daysLeft", "usable", "missing", "frame"), **err_responses},
    }, _handle_topic
