"""Shared read-only work progress facts for both works.list and desk status."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any

from scripts.media import utc_now_datetime
from studio._project_paths import ProjectStoreError, read_json
from studio.desk import approvals
from studio.roughcut import desk_steps, film_store
from studio.settings.desk_device import _OP_LABELS
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from studio.server import StudioApplication
    from typing import Literal, TypedDict

    class PendingAsk(TypedDict):
        askId: str
        state: Literal["pending"]
        requestId: str | None
        op: str | None
        targets: list[JsonRecord]


    class WorkPiece(TypedDict, total=False):
        id: str
        status: Literal["running", "confirmed", "partial", "review", "not_started"]
        videos: int
        photos: int
        pending: bool
        selected: int
        versions: int
        sourceMode: str


    class WorkJob(TypedDict):
        state: Literal["queued", "running", "stopping", "stopped", "failed", "interrupted", "done"] | None


    class ShotReview(TypedDict):
        selected: list[str]
        confirmed: bool
        partial: bool


    class NextAction(TypedDict):
        screen: str
        projectId: str
        action: str
        count: int | None


    class WorkFacts(TypedDict):
        step: int | None
        waiting: bool
        running: bool
        fromDesk: bool
        note: str
        videos: int | None
        photos: int | None
        films: int | None
        filmSec: int | None
        cutSec: int | None


STATUS_UNREADABLE_NOTE = "状态没读到"
_VALID_WORK_STATES = frozenset({"running", "confirmed", "partial", "review", "not_started"})
_VALID_JOB_STATES = frozenset(
    {None, "queued", "running", "stopping", "stopped", "failed", "interrupted", "done"}
)


def _require_text(value: JsonValue) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("invalid status text")
    return value


def _nonneg_int(value: JsonValue) -> int | None:
    if type(value) is int and value >= 0:
        return value
    return None


def _rounded_pos_sec(value: JsonValue) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return max(1, int(round(value))) if value < 0.5 else int(round(value))


def unreadable_work_facts(*, from_desk: bool = False) -> WorkFacts:
    """Return a fail-closed facts payload when a work's base record cannot be read."""
    return {
        "step": None,
        "waiting": False,
        "running": False,
        "fromDesk": bool(from_desk),
        "note": STATUS_UNREADABLE_NOTE,
        "videos": None,
        "photos": None,
        "films": None,
        "filmSec": None,
        "cutSec": None,
    }


def read_pending_asks(state_dir: Path | None) -> list[PendingAsk]:
    """Read live pending approval records, preserving op and targets for work matching."""
    if state_dir is None:
        return []
    directory = Path(state_dir) / "asks"
    try:
        paths = list(directory.iterdir())
    except FileNotFoundError:
        return []
    now = utc_now_datetime().timestamp()
    result: list[PendingAsk] = []
    for path in paths:
        if path.suffix != ".json":
            continue
        record = approvals._read(path)
        if record["state"] != "pending" or record["expiresAt"] <= now:
            continue
        quote = json.loads(record["quote"])
        approvals._quote(quote)
        targets = quote["targets"]
        request = next(
            (t["requestId"] for t in targets if isinstance(t, dict) and "requestId" in t),
            None,
        )
        result.append(
            {
                "askId": record["askId"],
                "state": "pending",
                "requestId": request,
                "op": quote.get("op"),
                "targets": targets,
            }
        )
    return result


def find_pending_ask(asks: list[PendingAsk] | None, project_id: str) -> PendingAsk | None:
    """Return the first live pending ask targeting project_id, if any."""
    if not isinstance(asks, list):
        return None
    for ask in asks:
        if not isinstance(ask, dict) or ask.get("state") != "pending":
            continue
        if ask.get("projectId") == project_id:
            return ask
        targets = ask.get("targets")
        if isinstance(targets, list):
            for target in targets:
                if target == project_id:
                    return ask
                if isinstance(target, dict) and target.get("projectId") == project_id:
                    return ask
    return None


_ASK_OP_STEP_PREFIXES = (
    ("shots.", 2),
    ("cut.", 3),
    ("edit.", 4),
    ("film.", 5),
)


def _ask_op_step(op: str | None) -> int:
    if not isinstance(op, str):
        return 0
    for prefix, step_no in _ASK_OP_STEP_PREFIXES:
        if op.startswith(prefix):
            return step_no
    return 0


def ask_op_label(op: str | None) -> str:
    """Map an ask operation name to its Chinese user-facing action name."""
    if isinstance(op, str) and op in _OP_LABELS:
        return _OP_LABELS[op]
    return "继续"


def read_films_summary(app: StudioApplication, project_id: str) -> tuple[int | None, int | None, bool]:
    """Read (film_count, latest_duration_sec, unreadable) via desk_steps._read_films."""
    store = getattr(app, "store", None)
    state_dir = getattr(store, "state_dir", None)
    if state_dir is None or not isinstance(state_dir, (str, Path)):
        return None, None, False
    if not isinstance(project_id, str) or not film_store._SAFE_ID_RE.match(project_id):
        return 0, None, False
    latest_film, film_count, _label, _thumb, film_bad, _final = desk_steps._read_films(
        app, project_id
    )
    if film_bad:
        return None, None, True
    raw_dur = latest_film.get("durationSeconds") if isinstance(latest_film, dict) else None
    return int(film_count), _rounded_pos_sec(raw_dur), False


def read_cut_sec(app: StudioApplication, project_id: str) -> tuple[int | None, bool]:
    """Read roughcut published plan duration in seconds without loading shots.json."""
    store = getattr(app, "store", None)
    state_dir = getattr(store, "state_dir", None)
    if state_dir is None or not isinstance(state_dir, (str, Path)):
        return None, False
    digest = hashlib.sha256(project_id.encode("utf-8")).hexdigest()
    path = Path(state_dir) / "roughcut" / "states" / f"{digest}.json"
    try:
        record = read_json(path, optional=True)
    except (ProjectStoreError, OSError, ValueError, TypeError):
        return None, True
    if record is None:
        return None, False
    if not isinstance(record, dict):
        return None, True
    published = record.get("published")
    if published is None:
        return None, False
    if not isinstance(published, dict):
        return None, True
    plan = published.get("plan")
    metrics = plan.get("metrics") if isinstance(plan, dict) else None
    raw_dur = metrics.get("duration_sec") if isinstance(metrics, dict) else None
    return _rounded_pos_sec(raw_dur), False


def evaluate_work(
    piece: WorkPiece,
    review: ShotReview | None,
    job: WorkJob | None,
    versions: int | None,
    handoff: JsonRecord | None,
    *,
    pending_ask: PendingAsk | None = None,
    from_desk: bool = False,
    films: int | None = None,
    film_sec: int | None = None,
    cut_sec: int | None = None,
    unreadable: frozenset[str] = frozenset(),
) -> tuple[str, int, NextAction, WorkFacts]:
    """Compute (group, step, next_action, facts) with one shared precedence table."""
    status = piece["status"]
    if status not in _VALID_WORK_STATES:
        raise ValueError("invalid work state")
    state = job["state"] if job is not None else None
    if state not in _VALID_JOB_STATES:
        raise ValueError("invalid job state")

    ids: set[str] = set()
    if review is not None:
        selected = review["selected"]
        if (
            not isinstance(selected, list)
            or type(review["confirmed"]) is not bool
            or type(review["partial"]) is not bool
        ):
            raise ValueError("invalid shot decision")
        ids = {_require_text(identifier) for identifier in selected}
        status = (
            "partial"
            if review["partial"]
            else "confirmed"
            if review["confirmed"]
            else "review"
            if ids or review.get("shots")
            else "not_started"
        )
    elif (status == "review" or piece.get("pending")) and "review" not in unreadable:
        # The aggregate selected count cannot prove which shots still belong to this cut.
        raise ValueError("missing shot decisions")

    videos = None if "piece" in unreadable else _nonneg_int(piece.get("videos"))
    photos = None if "piece" in unreadable else _nonneg_int(piece.get("photos"))
    piece_versions = _nonneg_int(versions if versions is not None else piece.get("versions")) or 0

    if "films" in unreadable:
        effective_films: int | None = None
        out_film_sec: int | None = None
    elif films is not None:
        effective_films = films if films > 0 else piece_versions
        out_film_sec = film_sec if films > 0 else None
    else:
        effective_films = piece_versions
        out_film_sec = None

    out_cut_sec = None if "cut" in unreadable else cut_sec
    pid = piece["id"]
    depends_on: set[str] = set()

    if state in ("queued", "running", "stopping") or (
        state is None and piece["status"] == "running"
    ):
        note = "正在挑镜头"
        group, number, screen, action_text, count, waiting, running = (
            "active", 2, "shots", "查看挑镜头进度", 0, False, True
        )
    elif state in ("failed", "interrupted", "stopped") or status == "partial":
        note = "挑镜头停在半路，能接着挑"
        group, number, screen, action_text, count, waiting, running = (
            "waiting", 2, "shots", "继续挑镜头", 0, True, False
        )
    elif status == "review" and ids:
        sel_count = len(ids)
        note = f"过目 {sel_count} 个精选"
        group, number, screen, action_text, count, waiting, running = (
            "waiting", 2, "shots", f"确认 {sel_count} 个精选", sel_count, True, False
        )
    elif handoff is not None and handoff.get("state") == "check-failed":
        note = "策划台交来的稿子要你看一下"
        group, number, screen, action_text, count, waiting, running = (
            "waiting", 4, "relay", "查看交来的稿子", 0, True, False
        )
    elif handoff is not None and handoff.get("candidate") and not effective_films:
        note = "第 1 版剪好了，等你精修"
        target = "direct" if handoff.get("line") == "direct" else "edit"
        group, number, screen, action_text, count, waiting, running = (
            "waiting", 4, target, "去精修", 0, True, False
        )
        depends_on.add("films")
    elif isinstance(effective_films, int) and effective_films > 0:
        note = f"出过 {effective_films} 版，能接着改"
        group, number, screen, action_text, count, waiting, running = (
            "active", 5, "film", "看成片", 0, False, False
        )
        depends_on.add("handoff")
    elif handoff is not None:
        note = "策划台交来的稿子"
        group, number, screen, action_text, count, waiting, running = (
            "active", 1, "relay", "查看交来的稿子", 0, False, False
        )
        depends_on.add("films")
    elif status == "confirmed":
        sel_count = len(ids) if review is not None else (_nonneg_int(piece.get("selected")) or 0)
        note = f"{sel_count} 个精选定好了，去配乐"
        group, number, screen, action_text, count, waiting, running = (
            "active", 3, "cut", "去配乐卡点", 0, False, False
        )
        depends_on.update(("films", "handoff"))
    elif status == "review" or (videos or 0) > 0 or (photos or 0) > 0:
        if (videos or 0) > 0:
            note = f"{videos} 段视频，还没挑"
        elif (photos or 0) > 0:
            note = f"{photos} 张照片，还没挑"
        else:
            note = "放了素材，还没挑"
        group, number, screen, action_text, count, waiting, running = (
            "active", 1, "shots", "去挑镜头", 0, False, False
        )
        depends_on.update(("films", "handoff"))
    else:
        note = "去整理台选素材" if piece.get("sourceMode") == "selection" else "还没有素材"
        group, number, screen, action_text, count, waiting, running = (
            "empty", 1, "shots", "选文件夹", 0, False, False
        )
        depends_on.update(("films", "handoff"))

    # Pending ask overlays waiting, step (at least the op's stage), and note
    # without discarding this work's screen or button.
    if pending_ask is not None:
        group = "waiting"
        waiting = True
        number = max(number, _ask_op_step(pending_ask.get("op")))
        note = f"等你点头，再{ask_op_label(pending_ask.get('op'))}"
        depends_on = set()

    if "piece" in unreadable or "review" in unreadable or (unreadable & depends_on):
        note = STATUS_UNREADABLE_NOTE

    facts: WorkFacts = {
        "step": number,
        "waiting": waiting,
        "running": running,
        "fromDesk": bool(from_desk),
        "note": note,
        "videos": videos,
        "photos": photos,
        "films": effective_films,
        "filmSec": out_film_sec,
        "cutSec": out_cut_sec,
    }
    action: NextAction = {
        "screen": screen,
        "projectId": pid,
        "action": action_text,
        "count": count,
    }
    return group, number, action, facts


def project_work_facts(
    app: StudioApplication,
    piece: WorkPiece,
    *,
    review: ShotReview | None = None,
    job: WorkJob | None = None,
    handoff: JsonRecord | None = None,
    asks: list[PendingAsk] | None = None,
    from_desk: bool = False,
    unreadable: set[str] | frozenset[str] = frozenset(),
) -> tuple[str, int, NextAction, WorkFacts]:
    """Load film and cut metadata for one work and evaluate through evaluate_work."""
    pid = piece["id"]
    flags = set(unreadable)
    films, film_sec, films_bad = read_films_summary(app, pid)
    if films_bad:
        flags.add("films")
    cut_sec, cut_bad = read_cut_sec(app, pid)
    if cut_bad:
        flags.add("cut")
    pending_ask = find_pending_ask(asks, pid)
    return evaluate_work(
        piece,
        review,
        job,
        piece.get("versions"),
        handoff,
        pending_ask=pending_ask,
        from_desk=from_desk,
        films=films,
        film_sec=film_sec,
        cut_sec=cut_sec,
        unreadable=frozenset(flags),
    )


def facts_for_unconnected(
    *,
    project_id: str,
    source_mode: str,
    from_desk: bool,
    asks: list[PendingAsk] | None = None,
    handoff: JsonRecord | None = None,
    unreadable: set[str] | frozenset[str] = frozenset(),
) -> WorkFacts:
    """Compute facts for a work without a connected legacy workspace."""
    piece: WorkPiece = {
        "id": project_id,
        "status": "not_started",
        "videos": 0,
        "photos": 0,
        "versions": 0,
        "pending": False,
        "sourceMode": source_mode,
    }
    _group, _step, _action, facts = evaluate_work(
        piece,
        None,
        None,
        0,
        handoff,
        pending_ask=find_pending_ask(asks, project_id),
        from_desk=from_desk,
        films=0,
        film_sec=None,
        cut_sec=None,
        unreadable=frozenset(unreadable),
    )
    return facts


__all__ = [
    "STATUS_UNREADABLE_NOTE",
    "ask_op_label",
    "evaluate_work",
    "facts_for_unconnected",
    "find_pending_ask",
    "project_work_facts",
    "read_cut_sec",
    "read_films_summary",
    "read_pending_asks",
    "unreadable_work_facts",
]
