import json

from scripts.atomic_write import write_json_atomic
from studio.desk.sessions import DeskError, _locked

from . import roster


def update(state, operation):
    path = state / "people.json"
    with _locked(path):
        try:
            raw = path.read_text(encoding="utf8")
        except FileNotFoundError:
            raw = None
        except (UnicodeError, OSError) as exc:
            raise DeskError(502, "roster_unreadable", "无法读取本机名册，已停止写入。") from exc
        try:
            book = roster.empty() if raw is None else json.loads(raw)
            if isinstance(book, dict):
                book.setdefault("selfGroups", {})  # Earlier rosters predate group confirmation.
            if not isinstance(book, dict) or not all(isinstance(book.get(k), dict) for k in roster.empty()):
                raise ValueError
        except ValueError as exc:
            raise DeskError(502, "roster_unreadable", "无法读取本机名册，已停止写入。") from exc
        try:
            previous = roster.records(book)
            before = json.dumps(book)
            data = operation(book)
            if json.dumps(book) != before:
                roster.advance(book, previous)
                write_json_atomic(path, book, random_temp=True, mode=0o600, allow_nan=False, fsync=True)
            return 200, {"data": data}
        except (ValueError, KeyError, TypeError, OverflowError) as exc:
            raise DeskError(400, "invalid_parameters", "请检查人物、日期和输入格式。") from exc
