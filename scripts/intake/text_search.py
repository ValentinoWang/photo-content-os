"""Search a single loaded library snapshot. Never follow media or sidecar paths."""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path, PurePosixPath

if __package__ and "." in __package__:
    from ..constants import ALLOWED_SHOTS
    from ..media import read_json_object
else:
    from constants import ALLOWED_SHOTS
    from media import read_json_object

_ZERO_SCAN_ID = "0" * 64
_VIDEO_EXTS = frozenset({".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm", ".lrf", ".lrv"})
_PHOTO_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".dng", ".arw", ".cr3", ".nef", ".rw2", ".orf"})
_PUBLIC_STATUS_DEFINITE = frozenset({"可以", "先别公开"})
_USE_ANCHORS = frozenset({"开场", "收尾", "转场"})
_ORIENTATION_CANON = {
    "竖屏": "竖屏", "竖拍": "竖屏", "竖版": "竖屏", "portrait": "竖屏", "vertical": "竖屏",
    "横屏": "横屏", "横拍": "横屏", "横版": "横屏", "landscape": "横屏", "horizontal": "横屏",
    "方形": "方形", "square": "方形",
}


class InvalidFilter(ValueError):
    """An unsupported search condition or an ungrounded selection."""


def _number(match):
    digits = "零一二三四五六七八九"
    word = match[0].replace("〇", "零").replace("两", "二")
    if all(c in digits for c in word):
        return "".join(str(digits.index(c)) for c in word)
    total = group = n = 0
    for c in word:
        if c in digits:
            n = digits.index(c)
        elif c == "万":
            total += (group + n) * 10000
            group = n = 0
        else:
            group += (n or 1) * {"十": 10, "百": 100, "千": 1000}[c]
            n = 0
    return str(total + group + n)


def _normal(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    return re.sub(r"[零〇一二两三四五六七八九十百千万]+", _number, text)


def _vocabulary():
    return read_json_object(Path(__file__).with_name("asset_terms.json"), error=ValueError, label="asset terms")


def _synonyms():
    synonyms = {}
    for group in _vocabulary()["synonyms"]:
        choices = tuple(map(_normal, group))
        synonyms.update(dict.fromkeys(choices, choices))
    return synonyms


def _words(query):
    if not isinstance(query, str) or len(query) > 500:
        raise InvalidFilter
    return re.sub(r"(\d)\s+(?=[年月日秒分])", r"\1", _normal(query)).split()


def _terms(words, synonyms):
    return [synonyms.get(word, (word,)) for word in dict.fromkeys(words)]


def _keywords(card):
    return (*card["tags"], card["place"], card["projectName"])


def _queries(query, entries, synonyms, *, fine=False):
    """Callers stop at the first nonempty result, before pagination or limiting."""
    words = _words(query)
    yield _terms(words, synonyms), ""
    if fine:
        cleaned = re.sub(r"想要|一段|一点|一些|适合|用来|用(?=[，。！？、 ]|$)|[，。！？、]", " ", query)
        cleaned_words = _words(cleaned)
        if cleaned_words and cleaned_words != words:
            words = cleaned_words
            yield _terms(words, synonyms), ""
    # Spaces are explicit search conditions. Never discard one to recover a match.
    if len(words) != 1:
        return
    phrase = words[0]
    vocabulary = set(synonyms)
    for card, _ in entries:
        for keyword in _keywords(card):
            if keyword and (word := _normal(keyword.strip())) and word in phrase:
                vocabulary.add(word)
    vocabulary.difference_update({"", "的", "在", "和", "与", "了"})
    lengths = sorted({len(w) for w in vocabulary}, reverse=True)
    parts = []
    pos = 0
    while pos < len(phrase):
        for size in lengths:
            if pos + size <= len(phrase) and (word := phrase[pos:pos + size]) in vocabulary:
                parts.append(word)
                pos += size
                break
        else:
            pos += 1
    if parts and parts != words:
        yield _terms(parts, synonyms), "按" + "".join(f"「{part}」" for part in parts) + "找到"


def _score(text, terms):
    normalized = _normal(text)
    return sum(any(word in normalized for word in choices) for choices in terms)


def _text(*values):
    return " ".join(v.strip() for v in values if isinstance(v, str) and v.strip())


def _limit(limit, maximum):
    if type(limit) is not int or limit <= 0:
        raise InvalidFilter
    return min(limit, maximum)


def _scope(asset_versions):
    if asset_versions is None:
        return None
    if not isinstance(asset_versions, list) or len(asset_versions) > 50:
        raise InvalidFilter
    keys = set()
    for item in asset_versions:
        if (not isinstance(item, dict) or not isinstance(item.get("assetId"), str)
                or not item["assetId"] or type(item.get("version")) is not int or item["version"] < 1):
            raise InvalidFilter
        keys.add((item["assetId"], item["version"]))
    return keys


def _public_status(raw):
    if isinstance(raw, str) and raw in _PUBLIC_STATUS_DEFINITE:
        return raw
    return "还没定"


def _use_terms(synonyms):
    words = set()
    for anchor in _USE_ANCHORS:
        words.update(synonyms.get(_normal(anchor), (_normal(anchor),)))
    return words


def _tag_rows(raw_tags, use_terms):
    rows = []
    for item in raw_tags or []:
        if isinstance(item, dict):
            value = item.get("value")
            if not isinstance(value, str) or not value:
                continue
            category = item.get("category") or "free"
            source = item.get("source") or "ai"
        elif isinstance(item, str) and item:
            value = item
            category = "free"
            source = "ai"
        else:
            continue
        if source in ("manual", "legacy"):
            source = "ai"
        if category == "free":
            category = "能用在哪" if _normal(value.strip()) in use_terms else "拍的什么"
        rows.append({"category": category, "value": value, "source": source})
    return rows


def _frame_url(asset_id, version):
    return f"/api/footage/frame/{_ZERO_SCAN_ID}/{asset_id}?v={version}&w=640"


def _kind(row):
    category = str(row.get("category") or "").lower()
    if category == "video":
        return "video"
    if category in ("photo", "image"):
        return "photo"
    rel = str(row.get("source_relative_path") or row.get("fileName") or "").lower()
    suffix = PurePosixPath(rel).suffix
    if suffix in _VIDEO_EXTS:
        return "video"
    if suffix in _PHOTO_EXTS:
        return "photo"
    if row.get("kind") in ("photo", "video"):
        return row["kind"]
    if row.get("durationMs") or row.get("segments") or row.get("speech"):
        return "video"
    return "photo"


def _archive_dir(rel):
    if not isinstance(rel, str) or not rel:
        return ""
    norm = rel.strip("/")
    if norm.startswith("素材归档/"):
        norm = norm[len("素材归档/"):]
    parent = PurePosixPath(norm).parent.as_posix()
    return "" if parent == "." else parent


def _use_in(usage):
    names = []
    seen = set()
    for bucket in ("added", "used"):
        for record in usage.get(bucket, []) or []:
            if isinstance(record, dict):
                name = (
                    record.get("projectName")
                    or record.get("title")
                    or record.get("name")
                    or record.get("projectTitle")
                    or record.get("workName")
                    or record.get("projectId")
                    or ""
                )
            elif isinstance(record, str):
                name = record
            else:
                name = ""
            if isinstance(name, str) and name.strip() and name.strip() not in seen:
                clean = name.strip()
                seen.add(clean)
                names.append(clean)
    return names


def _canon_orientation(raw):
    if not isinstance(raw, str) or not raw.strip():
        return ""
    return _ORIENTATION_CANON.get(raw.strip().casefold(), raw.strip())


def _date_sort_key(raw):
    if not isinstance(raw, str):
        return ""
    return re.sub(r"[^0-9]", "", raw)


def _versions(index, scope):
    """Only inherit stable identity fields. Never mix current text into an older version."""
    for asset in index["assets"]:
        key = asset.get("assetId") or asset["asset_id"]
        versions = asset.get("versions", [asset])
        current = asset.get("version", versions[-1].get("version", 1))
        for v in versions:
            version = v.get("version", 1)
            selected = version == current if scope is None else (key, version) in scope
            if not selected:
                continue
            if v.get("tier") == "建议删":
                continue
            row = {k: asset.get(k) for k in ("title", "source_project", "projectId", "projectName",
                                             "category", "public_status", "publicStatus", "sourceProject", "notes", "batchNote",
                                             "captured_at", "capturedAt", "takenAt", "place", "orientation",
                                             "durationMs", "chapters", "sourceTitle", "source_relative_path",
                                             "width", "height", "scene", "fileName", "archiveDir", "tagEdits", "kind")}
            row.update(v)
            row.update(assetId=key, version=version)
            yield row


def _card(row):
    usage = row.get("usage") or {}
    tags = [t if isinstance(t, str) else t["value"] for t in row.get("tags", [])]
    part = row.get("part") or {}
    no = part.get("no", row.get("partNo"))
    original = row.get("originalAssetId")
    source = part.get("sourceAssetId") or row.get("sourceAssetId") or (original if no else None)
    facts = row.get("facts") or row.get("description") or ""
    if isinstance(facts, dict):
        facts = _text(*facts.values())
    if isinstance(facts, list):
        facts = _text(*facts)
    project = row.get("projectId") or row.get("sourceProject") or row.get("source_project")
    kind = _kind(row)
    rel = row.get("source_relative_path") or ""
    file_name = row.get("fileName") or (PurePosixPath(rel).name if rel else "") or row.get("title") or ""
    archive_dir = row.get("archiveDir") if isinstance(row.get("archiveDir"), str) else _archive_dir(rel)
    use_in = _use_in(usage)
    frame = _frame_url(row["assetId"], row["version"])
    clip_url = f"/api/footage/clip/{_ZERO_SCAN_ID}/{row['assetId']}" if kind == "video" else None
    return {
        "assetId": row["assetId"], "version": row["version"],
        "title": row.get("title") or row.get("name") or "未命名素材",
        "kind": kind, "fileName": file_name, "archiveDir": archive_dir,
        "frame": frame, "clipUrl": clip_url,
        "facts": facts, "missingDescription": not facts, "tags": tags,
        "capturedAt": row.get("capturedAt") or row.get("captured_at") or row.get("takenAt") or "",
        "place": row.get("place") or "", "orientation": row.get("orientation") or "",
        "durationMs": row.get("durationMs"), "projectId": project, "projectName": row.get("projectName"),
        "starred": bool(row.get("starred") or usage.get("favorites")),
        "useCount": len(usage.get("used", [])), "useIn": use_in, "inWork": bool(use_in),
        "best": row.get("tier") == "特别好",
        "publicStatus": _public_status(row.get("publicStatus") or row.get("public_status")),
        "sourceAssetId": source, "partNo": no, "originalAssetId": None if no else original,
        "sourceStartMs": part.get("startMs", row.get("startMs")) if no else None,
        "sourceEndMs": part.get("endMs", row.get("endMs")) if no else None,
        "hasThumbnail": bool(row.get("thumbnails") or row.get("thumbRef")),
    }


def _matches(card, row, project, filters):
    usage = row.get("usage") or {}
    if project and card["projectId"] != project and not any(
        record.get("projectId") == project for kind in ("used", "added")
        for record in usage.get(kind, [])
    ):
        return False
    if filters.get("unused") and card["useCount"] or filters.get("starred") and not card["starred"]:
        return False
    if filters.get("inWork") and not card["inWork"]:
        return False
    if not set(filters.get("tags", [])).issubset(card["tags"]):
        return False
    for name in ("place", "orientation", "capturedAt"):
        if name not in filters:
            continue
        haystack = card[name]
        if name == "capturedAt" and haystack:
            m = re.match(r"(\d{4})-?(\d{2})-?(\d{2})", haystack)
            if m:
                y, mo, d = m.groups()
                haystack = f"{haystack} {y}-{mo}-{d} {y}{mo}{d}"
        if _score(haystack, filters[name]) != len(filters[name]):
            return False
    return True


def _check(project, filters, synonyms):
    if project is not None and (not isinstance(project, str) or not project):
        raise InvalidFilter
    if filters is None:
        return {}
    if not isinstance(filters, dict):
        raise InvalidFilter
    for key, value in filters.items():
        if key in ("unused", "starred", "inWork"):
            valid = isinstance(value, bool)
        elif key == "tags":
            valid = isinstance(value, list) and all(isinstance(t, str) and t for t in value)
        else:
            valid = key in ("place", "orientation", "capturedAt") and isinstance(value, str) and value.strip()
        if not valid:
            raise InvalidFilter
    return {k: _terms(_words(v), synonyms) if isinstance(v, str) else v for k, v in filters.items()}


def _description(card, row):
    date = card["capturedAt"]
    calendar = re.match(r"(\d{4})-?(\d{2})-?(\d{2})", date)
    if calendar:
        year, month, day = map(int, calendar.groups())
        date += f" {year}年{month}月{day}日"
    duration = card["durationMs"]
    length = f"{duration / 1000:g}秒 {duration / 60000:g}分钟" if duration else ""
    notes = (a.get("text") if isinstance(a, dict) else a for a in row.get("annotations", []))
    return _text(card["title"], card["facts"], *card["tags"], row.get("category"), row.get("note"),
                 row.get("notes"), row.get("batchNote"), *notes, card["place"], card["projectName"],
                 date, card["orientation"], length)


def _chapters(row):
    for chapter in row.get("chapters") or []:
        yield {"startMs": chapter["startMs"], "endMs": chapter["endMs"],
               "text": _text(chapter.get("text"), chapter.get("summary"), chapter.get("visual"))}


def _coarse_match(card, row, terms):
    if not terms:
        return True
    speech = list(row.get("speech", []))
    speech.extend({"startMs": s["startMs"], "endMs": s["endMs"], "text": s["speech"]}
                  for s in row.get("segments", []) if s.get("speech"))
    chapters = list(_chapters(row))
    description = _description(card, row)
    text = _text(description, *(s["text"] for s in speech), *(c["text"] for c in chapters))
    if _score(text, terms) != len(terms):
        return False
    for field, entries in (("speech", speech), ("chapter", chapters)):
        match = max(entries, key=lambda s: _score(s["text"], terms), default=None)
        if match and _score(match["text"], terms):
            card[field] = {k: match[k] for k in ("startMs", "endMs", "text")}
    return True


def _ref(card):
    return {key: card[key] for key in ("assetId", "version", "title", "partNo")}


def _facets(pool, use_terms):
    tag_counts = {}
    tag_cats = {}
    orient_counts = {}
    in_work = starred = unused = 0
    for card, row in pool:
        if card["inWork"]:
            in_work += 1
        if card["starred"]:
            starred += 1
        if not card["useCount"]:
            unused += 1
        seen_tags = set()
        for t in _tag_rows(row.get("tags", []), use_terms):
            val = t["value"]
            if val in seen_tags:
                continue
            seen_tags.add(val)
            tag_counts[val] = tag_counts.get(val, 0) + 1
            tag_cats.setdefault(val, t["category"])
        orient = _canon_orientation(card["orientation"])
        if orient:
            orient_counts[orient] = orient_counts.get(orient, 0) + 1
    tags = sorted(
        ({"value": val, "category": tag_cats[val], "count": count} for val, count in tag_counts.items()),
        key=lambda item: (-item["count"], item["category"], item["value"].casefold(), item["value"]),
    )
    orientation = sorted(
        ({"value": val, "count": count} for val, count in orient_counts.items()),
        key=lambda item: (-item["count"], item["value"]),
    )
    return {
        "total": len(pool),
        "inWork": in_work,
        "starred": starred,
        "unused": unused,
        "tags": tags,
        "orientation": orientation,
    }


def _detail_segments(row, default_frame):
    out = []
    for seg in row.get("segments") or []:
        if not isinstance(seg, dict):
            continue
        steady = seg.get("steady") if "steady" in seg else seg.get("stable")
        start_ms = seg.get("startMs")
        end_ms = seg.get("endMs")
        shot_val = seg.get("shot")
        best_ms_val = seg.get("bestMs")
        people_val = seg.get("people")
        out.append({
            "startMs": start_ms,
            "endMs": end_ms,
            "visual": seg.get("visual") or seg.get("text") or "",
            "steady": steady,
            "best": bool(seg.get("best")) or seg.get("decision") == "特别好",
            "frame": seg.get("frame") or default_frame,
            "shot": shot_val if isinstance(shot_val, str) and shot_val in ALLOWED_SHOTS else "",
            "bestMs": (
                best_ms_val
                if type(best_ms_val) is int
                and (type(start_ms) is not int or best_ms_val >= start_ms)
                and (type(end_ms) is not int or best_ms_val <= end_ms)
                else None
            ),
            "people": people_val if isinstance(people_val, bool) else None,
        })
    out.sort(key=lambda s: (s["startMs"] if type(s["startMs"]) is int else -1,
                            s["endMs"] if type(s["endMs"]) is int else -1))
    return out


def _detail_speech(row):
    out = []
    for s in row.get("speech") or []:
        if not isinstance(s, dict):
            continue
        out.append({
            "startMs": s.get("startMs"),
            "endMs": s.get("endMs"),
            "text": s.get("text") or "",
            "source": s.get("source") or "",
        })
    out.sort(key=lambda s: (s["startMs"] if type(s["startMs"]) is int else -1,
                            s["endMs"] if type(s["endMs"]) is int else -1))
    return out


def find_assets(index, query="", *, filters=None, projectId=None, assetVersions=None, limit=50,
                cursor=None, assetId=None):
    limit = _limit(limit, 50)
    synonyms = _synonyms()
    use_terms = _use_terms(synonyms)
    filters = _check(projectId, filters, synonyms)
    if cursor is not None and not re.fullmatch(r"[0-9]{1,10}", str(cursor)):
        raise InvalidFilter
    offset = int(cursor or 0)
    scope = _scope(assetVersions)
    entries = [(_card(row), row) for row in _versions(index, scope)]
    # Looking up one historical version must still resolve its parent and siblings.
    related = entries
    if assetId and scope is not None:
        related = [(_card(row), row) for row in _versions(index, None)]
    by_id = {c["assetId"]: c for c, _ in related}
    parts = {(c["sourceAssetId"], c["partNo"]): c for c, _ in related if c["partNo"]}
    repaired = {c["originalAssetId"] for c, _ in entries if c["originalAssetId"]}
    pool = [(card, row) for card, row in entries if card["assetId"] not in repaired]
    project_pool = (
        [(card, row) for card, row in pool if _matches(card, row, projectId, {})]
        if projectId else pool
    )
    projects = {}
    eligible = []
    for card, row in entries:
        if card["projectId"]:
            projects[card["projectId"]] = card["projectName"]
        if (assetId and card["assetId"] != assetId) or (not assetId and card["assetId"] in repaired):
            continue
        if _matches(card, row, projectId, filters):
            eligible.append((card, row))
    hit_pairs = []
    for terms, reason in _queries(query, eligible, synonyms):
        hit_pairs = [(card, row) for card, row in eligible if _coarse_match(card, row, terms)]
        if hit_pairs:
            break
    hits = []
    for card, row in hit_pairs:
        if original := by_id.get(card["originalAssetId"]):
            card["original"] = _ref(original)
        if no := card["partNo"]:
            source = card["sourceAssetId"]
            card["sourceTitle"] = by_id.get(source, {}).get("title") or row.get("sourceTitle")
            card["adjacent"] = [_ref(parts[source, n]) for n in (no-1, no+1) if (source, n) in parts]
        if assetId:
            card["segments"] = _detail_segments(row, card["frame"])
            card["speechRows"] = _detail_speech(row)
            card["tagRows"] = _tag_rows(row.get("tags", []), use_terms)
        hits.append(card)
    hits.sort(key=lambda h: _date_sort_key(h["capturedAt"]), reverse=True)
    hits.sort(key=lambda h: 0 if h["best"] else 1 if h["starred"] else 2)
    page = hits[offset:offset+limit]
    alternatives = list(dict.fromkeys(w for group in terms if len(group) > 1 for w in group
                                      if w not in _normal(query) and not w.isascii()))
    return {"hits": page, "total": len(hits), "revision": index["revision"],
            "libraryTotal": len(pool),
            "facets": _facets(project_pool, use_terms),
            "projects": [{"projectId": k, "name": v} for k, v in projects.items()],
            "cursor": str(offset+limit) if offset+limit < len(hits) else None,
            "reason": (reason or "按文字和拍摄信息找到") if hits else "没有对得上的素材",
            "suggestions": [] if hits else alternatives[:3] or ["少写一个词试试"]}


def _passages(row, card):
    """Only genuine shot text can supply a precise range. Chapters are coarse evidence."""
    best_by_range = {}
    for pos, seg in enumerate(row.get("segments", [])):
        stable = seg.get("stable")
        quality = ("稳定" if stable else "晃动") if isinstance(stable, bool) else stable
        quote = _text(seg.get("visual"), seg.get("speech"), seg.get("text"))
        if not quote:
            continue
        start, end = seg["startMs"], seg["endMs"]
        if type(start) is not int or type(end) is not int or not 0 <= start < end:
            raise ValueError("invalid segment")
        key = (start, end)
        is_human = 1 if seg.get("by") == "human" else 0
        timestamp = seg.get("updatedAt") or seg.get("at") or ""
        rank = (is_human, timestamp if isinstance(timestamp, str) else "", pos)
        prev = best_by_range.get(key)
        if prev is None or rank > prev[0]:
            best_by_range[key] = (rank, pos, start, end, quote, _text(quality, seg.get("use"), seg.get("fit"), seg.get("decision")))
    if best_by_range:
        for _, _, start, end, quote, info in sorted(best_by_range.values(), key=lambda item: item[1]):
            yield start, end, quote, info
    else:
        description = card["facts"] or _text(*(c["text"] for c in _chapters(row)))
        if description:
            yield None, None, description, ""


def _verify(picks, candidates):
    if not isinstance(picks, list) or len(picks) > 5:
        raise InvalidFilter
    selected = []
    for pick in picks:
        if not isinstance(pick, dict) or not isinstance(pick.get("引用"), str) or not pick["引用"]:
            raise InvalidFilter
        if pick.get("需补看") and any(pick.get(k) is not None for k in ("startMs", "endMs")):
            raise InvalidFilter
        match = next((item for item in candidates
                      if all(k in pick and pick[k] == item[k] for k in ("assetId", "version", "从", "到"))
                      and pick.get("需补看") is item["需补看"] and pick["引用"] in item["引用"]), None)
        if match is None:
            raise InvalidFilter
        selected.append(match)
    return selected


def _segment_matches(entries, terms, split):
    candidates = []
    for card, row in entries:
        context = _text(*_keywords(card)) if split else ""
        for start, end, quote, info in _passages(row, card):
            evidence = _text(quote, info)
            score = _score(evidence, terms)
            if terms and not score:
                continue
            # Metadata can complete a match, but never supply a timestamp on its own.
            if split and score < len(terms) and _score(_text(evidence, context), terms) != len(terms):
                continue
            reason = f"「{quote}」" + (f" · {info}" if info else "")
            if split:
                reason = f"{split} · {reason}"
            if card["publicStatus"] == "还没定":
                reason += "，能否公开还要确认"
            item = dict(_ref(card), startMs=start, endMs=end, reason=reason, 引用=quote,
                        从=None if start is None else start / 1000, 到=None if end is None else end / 1000,
                        需补看=start is None)
            candidates.append((score, item))
    return candidates


def find_segments(index, query="", *, assetVersions=None, projectId=None, filters=None, limit=5, picks=None, whole=False):
    """Rank exact version references locally. A project can also search its current shots directly."""
    limit = _limit(limit, 12)
    synonyms = _synonyms()
    filters = _check(projectId, filters, synonyms)
    if whole:
        if assetVersions is not None:
            raise InvalidFilter
        scope = None
    else:
        scope = _scope(assetVersions)
        if scope is None and not projectId:
            raise InvalidFilter
    eligible = []
    rows = list(_versions(index, scope))
    originals = {r.get("originalAssetId") for r in rows if not r.get("part")}
    for row in rows:
        if row["assetId"] in originals:
            continue
        card = _card(row)
        if card["publicStatus"] == "先别公开" or not _matches(card, row, projectId, filters):
            continue
        eligible.append((card, row))
    for terms, reason in _queries(query, eligible, synonyms, fine=True):
        candidates = _segment_matches(eligible, terms, reason)
        if candidates:
            break
    candidates.sort(key=lambda pair: pair[0], reverse=True)
    results = [item for _, item in candidates]
    if picks is not None:
        results = _verify(picks, results)
    segments = results[:limit]
    count = sum(s["需补看"] for s in segments)
    return {"segments": segments, "reason": (reason or "按文字匹配") if segments else "这几个里没有合适的一段",
            "suggestions": [] if segments else ["换个说法，或者少一个条件再找"],
            "reviewCount": count, "estimateCny": round(count * 0.15, 2)}
