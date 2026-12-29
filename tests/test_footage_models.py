"""F36: End-to-end tests for active CLI model switching and real FootageVision/FootageText."""
from __future__ import annotations

import base64
import http.client
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from threading import Thread

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
for p in (str(ROOT), str(SCRIPTS)):
    if p not in sys.path:
        sys.path.insert(0, p)

import llm  # noqa: E402
from media_ops import footage_models  # noqa: E402
from media_ops.footage_models import FootageModelError, FootageText, FootageVision, vision_timeout_sec  # noqa: E402
from scripts.atomic_write import write_bytes_atomic, write_json_atomic, write_text_atomic  # noqa: E402
from scripts.media import file_sha256, stable_json_hash  # noqa: E402
from studio.desk import cli  # noqa: E402
from studio.inbox_manifest import _cache  # noqa: E402
from studio.server import serve  # noqa: E402
from studio.settings.active_model import (  # noqa: E402
    ActiveModelError,
    probe_cli_statuses,
    read_choice,
    save_choice,
)


_FIXED_NOW = datetime(2026, 12, 29, 12, 0)


def _freeze_footage_now(monkeypatch, fixed_now: datetime) -> None:
    class _FrozenDatetimeMeta(type):
        def __instancecheck__(cls, instance):
            return isinstance(instance, datetime)

        def __subclasscheck__(cls, subclass):
            return issubclass(subclass, datetime)

    class _FrozenDatetime(datetime, metaclass=_FrozenDatetimeMeta):
        @classmethod
        def now(cls, tz=None):
            return fixed_now if tz is None else fixed_now.astimezone(tz)

        @classmethod
        def today(cls):
            return fixed_now

    monkeypatch.setattr(footage_models, "datetime", _FrozenDatetime)
    alt = sys.modules.get("scripts.media_ops.footage_models")
    if alt is not None and alt is not footage_models:
        monkeypatch.setattr(alt, "datetime", _FrozenDatetime)


@pytest.fixture(autouse=True)
def _freeze_quota_clock(monkeypatch):
    _freeze_footage_now(monkeypatch, _FIXED_NOW)


def _make_exec(path: Path, body: str) -> Path:
    write_text_atomic(path, "#!/usr/bin/env python3\n" + textwrap.dedent(body).lstrip())
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _fake_codex_script(log_path: Path, state_path: Path) -> str:
    return f"""
    import json, os, re, sys, time
    from pathlib import Path

    args = sys.argv[1:]
    state = json.loads(Path({str(state_path)!r}).read_text(encoding="utf-8"))
    if args[:2] == ["login", "status"]:
        if state.get("logged_in", True):
            print("Logged in using ChatGPT")
            raise SystemExit(0)
        print("Not logged in", file=sys.stderr)
        raise SystemExit(1)

    prompt = sys.stdin.read()
    out_path = None
    images = []
    i = 0
    while i < len(args):
        if args[i] == "-o" and i + 1 < len(args):
            out_path = Path(args[i + 1])
            i += 2
        elif args[i] == "--image" and i + 1 < len(args):
            images.append(args[i + 1])
            i += 2
        else:
            i += 1
    model = ""
    if "-m" in args:
        model = args[args.index("-m") + 1]

    record = {{
        "cli": "codex",
        "args": args,
        "model": model,
        "images": images,
        "prompt": prompt,
    }}
    with open({str(log_path)!r}, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\\n")

    mode = state.get("mode", "ok")
    if mode == "quota_after_one":
        counter_path = Path({str(state_path)!r}).with_name("codex-count.txt")
        count = int(counter_path.read_text(encoding="utf-8")) if counter_path.exists() else 0
        counter_path.write_text(str(count + 1), encoding="utf-8")
        if count >= 1:
            print("ERROR: You\u2019ve hit your usage limit. Visit https://chatgpt.com/settings/usage to purchase more credits or try again at Dec 30th, 2026 3:51 AM.", file=sys.stderr)
            raise SystemExit(1)
        mode = "ok"
    if mode == "timeout":
        time.sleep(5)
        raise SystemExit(0)
    if mode == "rate_limit":
        print("Error: HTTP 429 Too Many Requests - rate limit exceeded", file=sys.stderr)
        raise SystemExit(1)
    if mode == "quota":
        print("ERROR: You\u2019ve hit your usage limit. Visit https://chatgpt.com/settings/usage to purchase more credits or try again at Dec 30th, 2026 3:51 AM.", file=sys.stderr)
        raise SystemExit(1)
    if mode == "quota_no_time":
        print("ERROR: You\u2019ve hit your usage limit.", file=sys.stderr)
        raise SystemExit(1)
    if mode == "quota_bad_time":
        print("ERROR: You\u2019ve hit your usage limit. Try again at Foo 30th, 2026 3:51 AM.", file=sys.stderr)
        raise SystemExit(1)
    if mode == "not_logged_in":
        print("Error: Not logged in. Please run codex login.", file=sys.stderr)
        raise SystemExit(1)
    if mode == "bad_json":
        text = "not valid json {{"
    elif mode == "missing_id":
        text = json.dumps({{"only-wrong-id": {{"picture": "缺项"}}}}, ensure_ascii=False)
    elif mode == "text":
        text = json.dumps({{"fields": [{{"key": "place", "to": "海边"}}], "unheard": []}}, ensure_ascii=False)
    elif mode == "plain_text":
        text = "codex-shot-reply"
    else:
        ids = re.findall(r'"assetId":\\s*"([^"]+)"', prompt)
        payload = {{
            aid: {{
                "picture": f"Codex画面_{{aid}}",
                "scene": "01 外景",
                "facts": "阳光海面",
                "story": "开场空镜",
                "fit": "旅行短片",
                "tags": ["海边", "空镜"],
                "confidence": "high",
                "reason": "画面清楚",
                "segments": [],
                "tier": "可能有用",
                "tierReason": "正常",
            }}
            for aid in dict.fromkeys(ids)
        }}
        text = json.dumps(payload, ensure_ascii=False)
    if out_path is not None:
        out_path.write_text(text, encoding="utf-8")
    """


def _fake_claude_script(log_path: Path, state_path: Path) -> str:
    return f"""
    import json, os, re, sys, time
    from pathlib import Path

    args = sys.argv[1:]
    state = json.loads(Path({str(state_path)!r}).read_text(encoding="utf-8"))
    if args[:2] == ["auth", "status"]:
        print(json.dumps({{"loggedIn": bool(state.get("logged_in", True))}}))
        raise SystemExit(0 if state.get("logged_in", True) else 1)

    raw_in = sys.stdin.read()
    model = args[args.index("--model") + 1] if "--model" in args else ""
    is_stream = "stream-json" in args
    prompt_text = raw_in
    image_count = 0
    if is_stream:
        msg = json.loads(raw_in.strip().splitlines()[0])
        content = msg["message"]["content"]
        image_count = sum(1 for c in content if c.get("type") == "image")
        prompt_text = "\\n".join(c.get("text", "") for c in content if c.get("type") == "text")

    record = {{
        "cli": "claude",
        "args": args,
        "model": model,
        "image_count": image_count,
        "prompt": prompt_text,
    }}
    with open({str(log_path)!r}, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\\n")

    mode = state.get("mode", "ok")
    if mode == "timeout":
        time.sleep(5)
        raise SystemExit(0)
    if mode == "rate_limit":
        print("Error: HTTP 429 Too Many Requests - rate limit exceeded", file=sys.stderr)
        raise SystemExit(1)
    if mode == "quota":
        print("Error: insufficient_quota / usage limit reached", file=sys.stderr)
        raise SystemExit(1)
    if mode == "not_logged_in":
        print("Error: not logged in, please run claude login", file=sys.stderr)
        raise SystemExit(1)
    if mode == "bad_json":
        text = "broken-json"
    elif mode == "plain_text":
        text = "claude-shot-reply"
    elif mode == "text":
        text = json.dumps({{"fields": [{{"key": "place", "to": "山顶"}}], "unheard": []}}, ensure_ascii=False)
    else:
        ids = re.findall(r'"assetId":\\s*"([^"]+)"', prompt_text)
        payload = {{
            aid: {{
                "picture": f"Claude画面_{{aid}}",
                "scene": "02 山路",
                "facts": "林间阳光",
                "story": "转场空镜",
                "fit": "旅行短片",
                "tags": ["山路"],
                "confidence": "high",
                "reason": "主体清楚",
                "segments": [],
                "tier": "可能有用",
                "tierReason": "正常",
            }}
            for aid in dict.fromkeys(ids)
        }}
        text = json.dumps(payload, ensure_ascii=False)
    result_obj = {{"type": "result", "is_error": False, "result": text}}
    print(json.dumps(result_obj, ensure_ascii=False))
    """


def _read_calls(log_path: Path) -> list[dict]:
    if not log_path.exists():
        return []
    return [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]


@pytest.fixture
def fake_clis(tmp_path, monkeypatch):
    bin_dir = tmp_path / "fake-bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    log_path = tmp_path / "cli-calls.jsonl"
    codex_state_path = tmp_path / "codex-state.json"
    claude_state_path = tmp_path / "claude-state.json"
    write_json_atomic(codex_state_path, {"logged_in": True, "mode": "ok"})
    write_json_atomic(claude_state_path, {"logged_in": True, "mode": "ok"})
    _make_exec(bin_dir / "codex", _fake_codex_script(log_path, codex_state_path))
    _make_exec(bin_dir / "claude", _fake_claude_script(log_path, claude_state_path))
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.delenv("OPENCLAW_CREATIVE_PROVIDER", raising=False)
    monkeypatch.delenv("OPENCLAW_CREATIVE_MODEL", raising=False)
    monkeypatch.delenv("OPENCLAW_CODEX_BIN", raising=False)
    monkeypatch.delenv("OPENCLAW_CLAUDE_BIN", raising=False)
    monkeypatch.delenv("OPENCLAW_FOOTAGE_VISION_TIMEOUT_SEC", raising=False)
    yield {
        "bin_dir": bin_dir,
        "log": log_path,
        "codex_state": codex_state_path,
        "claude_state": claude_state_path,
    }
    llm.register_studio_choice_reader(None)


def _raw_http(port: int, method: str, path: str, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        hdrs = {"Host": f"127.0.0.1:{port}", **(headers or {})}
        if body is not None:
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, data, hdrs)
        resp = conn.getresponse()
        raw = resp.read()
        ctype = resp.getheader("Content-Type") or ""
        return resp.status, (json.loads(raw) if ctype.startswith("application/json") else raw)
    finally:
        conn.close()


@contextmanager
def _live_studio(state_dir: Path):
    server = serve(state_dir=state_dir, port=0)
    worker = Thread(target=server.serve_forever, args=(0.02,))
    worker.start()
    port = server.server_port
    app = next(
        cell.cell_contents
        for cell in server.RequestHandlerClass._write_request.__closure__
        if hasattr(cell.cell_contents, "direct_video")
    )
    try:
        session = server.desk_sessions
        cookie = session.exchange(session.link.split("#")[1]).split(";")[0]
        csrf = cli._request(port, "/api/bootstrap")[1]["csrfToken"]
        web = {"Cookie": cookie, "Origin": session.origin, "X-Content-OS-CSRF": csrf}
        yield server, app, port, web
    finally:
        server.shutdown()
        worker.join()
        server.server_close()


def _write_scan_photos(media_dir: Path, scan_id: str, count: int):
    media_dir.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), (40, 90, 140)).save(buf, "PNG")
    raw = buf.getvalue()
    rows = []
    for i in range(1, count + 1):
        name = f"IMG_{i:04d}.jpg"
        path = media_dir / name
        write_bytes_atomic(path, raw + f"-{i}".encode())
        rows.append({
            "filename": name,
            "extension": ".jpg",
            "media_id": str(i),
            "assetId": f"asset-{i}",
            "relative_path": name,
            "captured_local": f"2026-05-15T13:{(i // 60) % 60:02d}:{i % 60:02d}",
            "absolute_path": str(path),
            "sha256": file_sha256(path),
            "media_type": "image",
            "nearDuplicateId": f"unique-{i}",
        })
    write_json_atomic(_cache(scan_id + ".json"), {"manifest_version": 1, "items": rows})
    return stable_json_hash(sorted(r["assetId"] for r in rows)), rows


def _wait_job(port: int, job_id: str, headers: dict, timeout: float = 15.0):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        status, body = _raw_http(port, "POST", "/api/desk/run/jobs.show", body={"jobId": job_id}, headers=headers)
        assert status == 200, body
        last = body["data"]
        if last["state"] in {"done", "failed", "stopped"}:
            return last
        time.sleep(0.05)
    raise AssertionError(f"job did not finish: {last}")


def test_active_model_store_and_corruption_fail_closed(tmp_path, fake_clis):
    settings = tmp_path / "settings"
    settings.mkdir()
    default_choice = read_choice(settings)
    assert default_choice["provider"] == "codex_cli"
    assert default_choice["source"] == "default"

    saved = save_choice(settings, "claude_cli", expected_revision=1)
    assert saved["provider"] == "claude_cli"
    assert saved["label"] == "Claude Code"
    assert saved["revision"] == 2
    assert read_choice(settings)["provider"] == "claude_cli"

    with pytest.raises(ActiveModelError) as conflict:
        save_choice(settings, "codex_cli", expected_revision=1)
    assert conflict.value.code == "revision_conflict"

    for bad in ("{not json", json.dumps({"schema_version": 99, "revision": 1, "provider": "codex_cli"}),
                json.dumps({"schema_version": 1, "revision": 1, "provider": "unknown_x"})):
        write_text_atomic(settings / "active-model.json", bad)
        with pytest.raises(ActiveModelError) as exc:
            read_choice(settings)
        assert exc.value.code == "active_model_unreadable"

    real_file = tmp_path / "real.json"
    write_text_atomic(real_file, json.dumps({"schema_version": 1, "revision": 1, "provider": "codex_cli"}))
    link = settings / "active-model.json"
    link.unlink()
    link.symlink_to(real_file)
    with pytest.raises(ActiveModelError) as exc:
        read_choice(settings)
    assert exc.value.code == "active_model_unreadable"

    # Probe returns local login state without sending generation requests
    write_json_atomic(fake_clis["claude_state"], {"logged_in": False, "mode": "ok"})
    statuses = {s["provider"]: s for s in probe_cli_statuses()}
    assert statuses["codex_cli"]["statusText"] == "这台电脑已登录"
    assert statuses["codex_cli"]["available"] is True
    assert statuses["claude_cli"]["statusText"] == "装了，没登录"
    assert statuses["claude_cli"]["available"] is False
    assert "claude" in statuses["claude_cli"]["help"]
    assert "再查一次" in statuses["claude_cli"]["help"]
    assert _read_calls(fake_clis["log"]) == []


def test_llm_priority_and_claude_never_gets_gpt_model(monkeypatch, fake_clis):
    monkeypatch.setenv("OPENCLAW_CREATIVE_PROVIDER", "codex_cli")
    monkeypatch.setenv("OPENCLAW_CREATIVE_MODEL", "gpt-5.6-terra")
    assert llm.configured_provider() == "codex_cli"
    assert llm.configured_model() == "gpt-5.6-terra"

    llm.register_studio_choice_reader(lambda: {"provider": "claude_cli"})
    assert llm.configured_provider() == "claude_cli"
    # Env gpt-* must never be passed to Claude Code
    claude_model = llm.configured_model()
    assert not claude_model.lower().startswith("gpt-")
    assert claude_model == llm.DEFAULT_CLAUDE_MODEL
    # Explicit call argument beats Studio choice
    assert llm.configured_provider("codex_cli") == "codex_cli"
    # Explicit gpt-* passed to Claude is still blocked
    assert not llm.configured_model("gpt-5.6-terra", provider="claude_cli").lower().startswith("gpt-")

    write_json_atomic(fake_clis["claude_state"], {"logged_in": True, "mode": "plain_text"})
    reply = llm.generate_text(system_prompt="只回测试", user_prompt="挑镜头测试")
    assert reply == "claude-shot-reply"
    calls = _read_calls(fake_clis["log"])
    assert len(calls) == 1
    assert calls[0]["cli"] == "claude"
    assert not calls[0]["model"].lower().startswith("gpt-")


def test_live_studio_end_to_end_codex_then_switch_claude_and_shots_follow(tmp_path, monkeypatch, fake_clis):
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(tmp_path / "media"))
    state_dir = tmp_path / "state"
    scan_a = "1" * 64
    scan_b = "2" * 64
    batch_a, rows_a = _write_scan_photos(tmp_path / "media-a", scan_a, 2)
    batch_b, _ = _write_scan_photos(tmp_path / "media-b", scan_b, 2)

    with _live_studio(state_dir) as (_, app, port, web):
        assert isinstance(app.footage_vision, FootageVision)
        assert isinstance(app.footage_text_model, FootageText)

        # 1) Default Codex quote
        status, pending = _raw_http(
            port, "POST", "/api/desk/run/footage.draft",
            body={"scanId": scan_a, "batchId": batch_a, "look": True}, headers=web,
        )
        assert status == 428, pending
        ask = pending["ask"]
        assert ask["via"] == "Codex"
        assert ask["billing"] == "quota"
        assert ask["cap"] == 0
        assert ask["frames"] == 2
        assert ask["calls"] == 1

        # 2) Approve -> fake codex runs -> names reflect fake codex output
        status, decided = _raw_http(
            port, "POST", "/api/desk/run/asks.decide",
            body={"askId": pending["askId"], "decision": "approve"}, headers=web,
        )
        assert status == 200, decided
        final = _wait_job(port, decided["data"]["receipt"]["jobId"], web)
        assert final["state"] == "done", final
        names = [n["picture"] for n in final["receipt"]["names"]]
        assert names == ["Codex画面_asset-1", "Codex画面_asset-2"]

        calls = _read_calls(fake_clis["log"])
        assert len(calls) == 1 and calls[0]["cli"] == "codex"
        assert len(calls[0]["images"]) == 2
        # Temp image files deleted after call
        assert all(not Path(p).exists() for p in calls[0]["images"])
        # Original media paths never leaked into prompt
        for row in rows_a:
            assert row["absolute_path"] not in calls[0]["prompt"]

        # 3) Switch to Claude Code via Studio settings API
        status, switched = _raw_http(
            port, "POST", "/api/settings/active-model",
            body={"provider": "claude_cli", "expectedRevision": 1}, headers=web,
        )
        assert status == 200, switched
        assert switched["activeModel"]["provider"] == "claude_cli"
        assert switched["activeModel"]["label"] == "Claude Code"

        # 4) Next footage.draft quotes Claude Code and runs fake claude
        status, pending_b = _raw_http(
            port, "POST", "/api/desk/run/footage.draft",
            body={"scanId": scan_b, "batchId": batch_b, "look": True}, headers=web,
        )
        assert status == 428, pending_b
        assert pending_b["ask"]["via"] == "Claude Code"
        assert pending_b["ask"]["billing"] == "quota"
        assert pending_b["ask"]["cap"] == 0

        status, decided_b = _raw_http(
            port, "POST", "/api/desk/run/asks.decide",
            body={"askId": pending_b["askId"], "decision": "approve"}, headers=web,
        )
        assert status == 200, decided_b
        final_b = _wait_job(port, decided_b["data"]["receipt"]["jobId"], web)
        assert final_b["state"] == "done", final_b
        assert [n["picture"] for n in final_b["receipt"]["names"]] == ["Claude画面_asset-1", "Claude画面_asset-2"]

        calls = _read_calls(fake_clis["log"])
        assert len(calls) == 2 and calls[1]["cli"] == "claude"
        assert calls[1]["image_count"] == 2
        assert not calls[1]["model"].lower().startswith("gpt-")

        # 5) Existing llm.generate_text callers (e.g. shot selection) also follow the switch
        write_json_atomic(fake_clis["claude_state"], {"logged_in": True, "mode": "plain_text"})
        assert llm.generate_text(system_prompt="s", user_prompt="u") == "claude-shot-reply"
        assert _read_calls(fake_clis["log"])[-1]["cli"] == "claude"

        # 6) FootageText uses 30s timeout and same active provider
        write_json_atomic(fake_clis["claude_state"], {"logged_in": True, "mode": "text"})
        text_out = app.footage_text_model(prompt="把地点改成山顶", scope="one", text="把地点改成山顶")
        assert json.loads(text_out)["fields"] == [{"key": "place", "to": "山顶"}]
        assert app.footage_text_model.timeout_sec == 30
        assert _read_calls(fake_clis["log"])[-1]["cli"] == "claude"

        # 7) Unavailable provider cannot be selected via API
        write_json_atomic(fake_clis["codex_state"], {"logged_in": False, "mode": "ok"})
        status, err = _raw_http(
            port, "POST", "/api/settings/active-model",
            body={"provider": "codex_cli", "expectedRevision": 2}, headers=web,
        )
        assert status == 400 and err["error"]["code"] == "provider_unavailable"
        assert "codex login" in err["error"]["message"]


def test_classify_cli_error_avoids_false_positives_and_splits_rate_limit():
    # Negative examples: numbers inside tokens/bytes, bare 'quota' in prose, old lines > 20 lines ago
    assert llm.classify_cli_error("tokens used 14010\n") is None
    assert llm.classify_cli_error("saved 4290 bytes\n") is None
    assert llm.classify_cli_error("This is a normal explanation mentioning quota policy.\n") is None
    stale_header = "HTTP 429 error: too many requests\n" + "\n".join(f"line {i}" for i in range(25))
    assert llm.classify_cli_error(stale_header) is None
    # Positive examples: standalone status code on error/status/http line & distinct rate_limited vs quota_exhausted
    assert llm.classify_cli_error("HTTP 429 error: please retry later") == "rate_limited"
    assert llm.classify_cli_error("status: 401 unauthorized") == "not_logged_in"
    assert llm.classify_cli_error("Error: insufficient_quota / usage limit reached") == "quota_exhausted"


def test_quota_retry_time_parsing_and_formatting(monkeypatch):
    from media_ops.footage_models import _friendly_error

    real_codex = (
        "ERROR: You\u2019ve hit your usage limit. Visit https://chatgpt.com/settings/usage "
        "to purchase more credits or try again at Dec 30th, 2026 3:51 AM."
    )
    assert llm.classify_cli_error(real_codex) == "quota_exhausted"
    parsed = llm.extract_quota_retry_at(real_codex)
    assert parsed == datetime(2026, 12, 30, 3, 51)
    err = _friendly_error("quota_exhausted", "codex_cli", retry_at=parsed)
    assert err.message == "Codex 的额度用完了，12 月 30 日 03:51 恢复。先换成 Claude Code 也行"
    for forbidden in ("今天的", "明天再来", "chatgpt.com", "ERROR:", "You\u2019ve"):
        assert forbidden not in err.message

    # Same-day recovery time (fixed "now" on the same day, independent of wall clock)
    _freeze_footage_now(monkeypatch, datetime(2026, 12, 30, 0, 1))
    today_err = _friendly_error("quota_exhausted", "codex_cli", retry_at=parsed)
    assert today_err.message == "Codex 的额度用完了，今天 03:51 恢复。先换成 Claude Code 也行"

    # Missing time
    assert llm.extract_quota_retry_at("ERROR: You\u2019ve hit your usage limit.") is None
    no_time_err = _friendly_error("quota_exhausted", "codex_cli", retry_at=None)
    assert no_time_err.message == "Codex 的额度用完了。先换成 Claude Code，或等额度恢复"
    assert "今天的" not in no_time_err.message and "明天再来" not in no_time_err.message

    # Claude Code without real sample falls back cleanly
    claude_err = _friendly_error("quota_exhausted", "claude_cli", retry_at=None)
    assert claude_err.message == "Claude Code 的额度用完了。先换成 Codex，或等额度恢复"

    # Malformed / unknown month / impossible date must not raise and return None
    for bad in (
        "ERROR: usage limit. try again at Foo 30th, 2026 3:51 AM.",
        "ERROR: usage limit. try again at Feb 30th, 2026 3:51 AM.",
        "ERROR: usage limit. try again at Dec 30th, 2026 25:99 AM.",
        "ERROR: usage limit. try again at Dec 30th, 2026 0:15 PM.",
    ):
        assert llm.extract_quota_retry_at(bad) is None


def test_validate_decision_optional_shot_best_ms_people(caplog):
    import logging
    from media_ops.footage_models import _validate_decision

    base = {
        "picture": "海边日落",
        "scene": "01 外景",
        "facts": "太阳落到海平线",
        "story": "结尾空镜",
        "fit": "旅行短片",
        "tags": ["海边"],
        "confidence": "high",
        "reason": "清楚",
        "tier": "可能有用",
        "tierReason": "正常",
    }

    # 1) Valid new fields (including boundary bestMs and people=False)
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        ok_out = _validate_decision(
            {
                **base,
                "segments": [
                    {"startMs": 1000, "endMs": 4000, "line": "远景海面", "shot": "远景", "bestMs": 1000, "people": False},
                    {"startMs": 4000, "endMs": 8000, "line": "人物转身", "shot": "中景", "bestMs": 6200, "people": True},
                    {"startMs": 8000, "endMs": 10000, "line": "手部特写", "shot": "近景", "bestMs": 10000, "people": False},
                ],
            },
            provider="codex_cli",
        )
    assert ok_out["segments"] == [
        {"startMs": 1000, "endMs": 4000, "line": "远景海面", "shot": "远景", "bestMs": 1000, "people": False},
        {"startMs": 4000, "endMs": 8000, "line": "人物转身", "shot": "中景", "bestMs": 6200, "people": True},
        {"startMs": 8000, "endMs": 10000, "line": "手部特写", "shot": "近景", "bestMs": 10000, "people": False},
    ]
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]

    # 2) Legacy response without the three fields stays identical
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        legacy_out = _validate_decision(
            {**base, "segments": [{"startMs": 0, "endMs": 3000, "line": "旧版返回"}]},
            provider="codex_cli",
        )
    assert legacy_out["segments"] == [{"startMs": 0, "endMs": 3000, "line": "旧版返回"}]
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]

    # 3) Invalid values drop only the bad field, log warning, and do not fail the whole call
    bad_cases = [
        {"startMs": 1000, "endMs": 4000, "line": "错景别", "shot": "特写", "bestMs": 2000, "people": True},
        {"startMs": 1000, "endMs": 4000, "line": "毫秒越界", "shot": "中景", "bestMs": 5000, "people": False},
        {"startMs": 1000, "endMs": 4000, "line": "毫秒字符串", "shot": "近景", "bestMs": "2000", "people": True},
        {"startMs": 1000, "endMs": 4000, "line": "毫秒布尔", "bestMs": True},
        {"startMs": 1000, "endMs": 4000, "line": "人字段错类型", "people": "yes"},
        {"startMs": 1000, "endMs": 4000, "line": "人字段数字", "people": 1},
    ]
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        bad_out = _validate_decision({**base, "segments": bad_cases}, provider="codex_cli")
    assert bad_out["segments"] == [
        {"startMs": 1000, "endMs": 4000, "line": "错景别", "bestMs": 2000, "people": True},
        {"startMs": 1000, "endMs": 4000, "line": "毫秒越界", "shot": "中景", "people": False},
        {"startMs": 1000, "endMs": 4000, "line": "毫秒字符串", "shot": "近景", "people": True},
        {"startMs": 1000, "endMs": 4000, "line": "毫秒布尔"},
        {"startMs": 1000, "endMs": 4000, "line": "人字段错类型"},
        {"startMs": 1000, "endMs": 4000, "line": "人字段数字"},
    ]
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 6
    assert any("field=shot" in m and "type=str" in m and "startMs=1000" in m and "endMs=4000" in m for m in warnings)
    assert any("field=bestMs" in m and "type=int" in m and "startMs=1000" in m and "endMs=4000" in m for m in warnings)
    assert any("field=bestMs" in m and "type=str" in m for m in warnings)
    assert any("field=bestMs" in m and "type=bool" in m for m in warnings)
    assert any("field=people" in m and "type=str" in m for m in warnings)
    assert any("field=people" in m and "type=int" in m for m in warnings)
    for m in warnings:
        assert "value=" not in m
        for leaked in ("特写", "5000", "2000", "yes"):
            assert leaked not in m


def test_vision_prompt_describes_shot_best_ms_and_people(fake_clis):
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), (20, 40, 60)).save(buf, "PNG")
    blob = buf.getvalue()
    vision = FootageVision()
    vision.analyze([{"assetId": "a1", "images": [blob], "motion": []}], execution_id="prompt-check")
    calls = _read_calls(fake_clis["log"])
    assert len(calls) == 1
    prompt_text = calls[0]["prompt"]
    for token in ("shot", "bestMs", "people", "远景", "中景", "近景", "毫秒"):
        assert token in prompt_text


def test_footage_vision_error_modes_and_temp_cleanup(tmp_path, monkeypatch, fake_clis):
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), (10, 20, 30)).save(buf, "PNG")
    blob = buf.getvalue()
    sample = [{"assetId": "a1", "image": blob, "images": [blob], "note": "", "annotations": [], "motion": []}]
    vision = FootageVision()

    assert vision_timeout_sec(1) > 0
    assert vision_timeout_sec(10) > vision_timeout_sec(1)
    assert vision_timeout_sec(1) == 90
    assert vision_timeout_sec(4) == 90
    assert vision_timeout_sec(5) == 105
    monkeypatch.setenv("OPENCLAW_FOOTAGE_VISION_TIMEOUT_SEC", "30")
    assert vision_timeout_sec(1) == 30
    monkeypatch.setenv("OPENCLAW_FOOTAGE_VISION_TIMEOUT_SEC", "150")
    assert vision_timeout_sec(1) == 150
    monkeypatch.delenv("OPENCLAW_FOOTAGE_VISION_TIMEOUT_SEC", raising=False)

    # Bad JSON
    write_json_atomic(fake_clis["codex_state"], {"logged_in": True, "mode": "bad_json"})
    with pytest.raises(FootageModelError) as exc_bad:
        vision.analyze(sample, execution_id="e1")
    assert exc_bad.value.code == "invalid_output"
    assert exc_bad.value.may_double_charge is True
    assert "格式不对" in exc_bad.value.message

    # Missing / mismatched asset IDs
    write_json_atomic(fake_clis["codex_state"], {"logged_in": True, "mode": "missing_id"})
    with pytest.raises(FootageModelError) as exc_ids:
        vision.analyze(sample, execution_id="e2")
    assert exc_ids.value.code == "invalid_output"
    assert exc_ids.value.may_double_charge is True
    assert "编号对不上" in exc_ids.value.message

    # Rate limited (distinct from quota exhausted, not charged)
    write_json_atomic(fake_clis["codex_state"], {"logged_in": True, "mode": "rate_limit"})
    with pytest.raises(FootageModelError) as exc_rate:
        vision.analyze(sample, execution_id="e2b")
    assert exc_rate.value.code == "rate_limited"
    assert exc_rate.value.may_double_charge is False
    assert exc_rate.value.message == "Codex 这会儿太忙，过几分钟再点一次"

    # Quota exhausted (exact real Codex message with recovery date, not charged)
    write_json_atomic(fake_clis["codex_state"], {"logged_in": True, "mode": "quota"})
    with pytest.raises(FootageModelError) as exc_quota:
        vision.analyze(sample, execution_id="e3")
    assert exc_quota.value.code == "quota_exhausted"
    assert exc_quota.value.may_double_charge is False
    assert exc_quota.value.message == "Codex 的额度用完了，12 月 30 日 03:51 恢复。先换成 Claude Code 也行"
    assert "chatgpt.com" not in exc_quota.value.message
    assert "今天的" not in exc_quota.value.message and "明天再来" not in exc_quota.value.message

    # Quota exhausted without recovery time
    write_json_atomic(fake_clis["codex_state"], {"logged_in": True, "mode": "quota_no_time"})
    with pytest.raises(FootageModelError) as exc_quota_no_time:
        vision.analyze(sample, execution_id="e3b")
    assert exc_quota_no_time.value.code == "quota_exhausted"
    assert exc_quota_no_time.value.may_double_charge is False
    assert exc_quota_no_time.value.message == "Codex 的额度用完了。先换成 Claude Code，或等额度恢复"

    # Quota exhausted with malformed recovery time falls back without crashing
    write_json_atomic(fake_clis["codex_state"], {"logged_in": True, "mode": "quota_bad_time"})
    with pytest.raises(FootageModelError) as exc_quota_bad_time:
        vision.analyze(sample, execution_id="e3c")
    assert exc_quota_bad_time.value.code == "quota_exhausted"
    assert exc_quota_bad_time.value.may_double_charge is False
    assert exc_quota_bad_time.value.message == "Codex 的额度用完了。先换成 Claude Code，或等额度恢复"

    # Not logged in (not charged)
    write_json_atomic(fake_clis["codex_state"], {"logged_in": True, "mode": "not_logged_in"})
    with pytest.raises(FootageModelError) as exc_auth:
        vision.analyze(sample, execution_id="e4")
    assert exc_auth.value.code == "not_logged_in"
    assert exc_auth.value.may_double_charge is False
    assert "codex login" in exc_auth.value.message

    # Timeout (stays distinct + mayDoubleCharge=True)
    monkeypatch.setenv("OPENCLAW_FOOTAGE_VISION_TIMEOUT_SEC", "1")
    write_json_atomic(fake_clis["codex_state"], {"logged_in": True, "mode": "timeout"})
    with pytest.raises(FootageModelError) as exc_timeout:
        vision.analyze(sample, execution_id="e5")
    assert exc_timeout.value.code == "timeout"
    assert exc_timeout.value.may_double_charge is True
    assert "超时" in exc_timeout.value.message and "不知道" in exc_timeout.value.message

    # CLI missing (not charged)
    monkeypatch.setenv("OPENCLAW_CODEX_BIN", "nonexistent-codex-binary-f36")
    with pytest.raises(FootageModelError) as exc_missing:
        vision.analyze(sample, execution_id="e6")
    assert exc_missing.value.code == "cli_missing"
    assert exc_missing.value.may_double_charge is False
    assert "还没装" in exc_missing.value.message

    # Distinct error messages for all modes
    messages = {
        exc_bad.value.message,
        exc_ids.value.message,
        exc_rate.value.message,
        exc_quota.value.message,
        exc_auth.value.message,
        exc_timeout.value.message,
        exc_missing.value.message,
    }
    assert len(messages) == 7

    # All recorded temp image files were cleaned up
    for call in _read_calls(fake_clis["log"]):
        for img_path in call.get("images", []):
            assert not Path(img_path).exists()


def test_live_studio_surfaces_quota_error_message_in_job_step(tmp_path, monkeypatch, fake_clis):
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(tmp_path / "media"))
    state_dir = tmp_path / "state"
    scan_id = "3" * 64
    batch_id, _ = _write_scan_photos(tmp_path / "media-err", scan_id, 1)
    write_json_atomic(fake_clis["codex_state"], {"logged_in": True, "mode": "quota"})

    with _live_studio(state_dir) as (_, _, port, web):
        status, pending = _raw_http(
            port, "POST", "/api/desk/run/footage.draft",
            body={"scanId": scan_id, "batchId": batch_id, "look": True}, headers=web,
        )
        assert status == 428
        status, decided = _raw_http(
            port, "POST", "/api/desk/run/asks.decide",
            body={"askId": pending["askId"], "decision": "approve"}, headers=web,
        )
        assert status == 200
        final = _wait_job(port, decided["data"]["receipt"]["jobId"], web)
        assert final["state"] == "failed"
        assert final["step"] == "Codex 的额度用完了，12 月 30 日 03:51 恢复。先换成 Claude Code 也行"
        recovery = final["progress"]["reviewRecovery"]
        assert recovery["mayDoubleCharge"] is False
        assert recovery["errorCode"] == "quota_exhausted"


def test_quota_failure_after_first_chunk_resumes_on_claude_without_ack(tmp_path, monkeypatch, fake_clis):
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(tmp_path / "media"))
    state_dir = tmp_path / "state"
    scan_id = "4" * 64
    batch_id, _ = _write_scan_photos(tmp_path / "media-resume", scan_id, 70)
    write_json_atomic(fake_clis["codex_state"], {"logged_in": True, "mode": "quota_after_one"})
    write_json_atomic(fake_clis["claude_state"], {"logged_in": True, "mode": "ok"})

    with _live_studio(state_dir) as (_, _, port, web):
        req = {"scanId": scan_id, "batchId": batch_id, "look": True}
        status, pending = _raw_http(port, "POST", "/api/desk/run/footage.draft", body=req, headers=web)
        assert status == 428 and pending["ask"]["calls"] == 2 and pending["ask"]["frames"] == 70

        status, decided = _raw_http(
            port, "POST", "/api/desk/run/asks.decide",
            body={"askId": pending["askId"], "decision": "approve"}, headers=web,
        )
        assert status == 200
        first_final = _wait_job(port, decided["data"]["receipt"]["jobId"], web, timeout=30.0)
        assert first_final["state"] == "failed", first_final
        assert first_final["step"] == "Codex 的额度用完了，12 月 30 日 03:51 恢复。先换成 Claude Code 也行"
        recovery = first_final["progress"]["reviewRecovery"]
        assert recovery["mayDoubleCharge"] is False
        assert recovery["completedCalls"] == 1
        assert recovery["totalCalls"] == 2

        # Switch to Claude Code in Settings
        status, switched = _raw_http(
            port, "POST", "/api/settings/active-model",
            body={"provider": "claude_cli", "expectedRevision": 1}, headers=web,
        )
        assert status == 200 and switched["activeModel"]["provider"] == "claude_cli"

        # Resume WITHOUT ackDoubleCharge
        status, resumed = _raw_http(
            port, "POST", "/api/desk/run/footage.draft",
            body={**req, "resume": True}, headers=web,
        )
        assert status == 200, resumed
        final = _wait_job(port, resumed["data"]["jobId"], web, timeout=30.0)
        assert final["state"] == "done", final

        calls = _read_calls(fake_clis["log"])
        codex_calls = [c for c in calls if c["cli"] == "codex"]
        claude_calls = [c for c in calls if c["cli"] == "claude"]
        assert len(codex_calls) == 2
        assert len(claude_calls) == 1
        assert claude_calls[0]["image_count"] == 6
        names = [n["picture"] for n in final["receipt"]["names"]]
        assert sum(n.startswith("Codex画面_") for n in names) == 64
        assert sum(n.startswith("Claude画面_") for n in names) == 6


def test_timeout_requires_ack_double_charge_to_resume(tmp_path, monkeypatch, fake_clis):
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(tmp_path / "media"))
    monkeypatch.setenv("OPENCLAW_FOOTAGE_VISION_TIMEOUT_SEC", "1")
    state_dir = tmp_path / "state"
    scan_id = "5" * 64
    batch_id, _ = _write_scan_photos(tmp_path / "media-timeout", scan_id, 1)
    write_json_atomic(fake_clis["codex_state"], {"logged_in": True, "mode": "timeout"})

    with _live_studio(state_dir) as (_, _, port, web):
        req = {"scanId": scan_id, "batchId": batch_id, "look": True}
        status, pending = _raw_http(port, "POST", "/api/desk/run/footage.draft", body=req, headers=web)
        assert status == 428
        status, decided = _raw_http(
            port, "POST", "/api/desk/run/asks.decide",
            body={"askId": pending["askId"], "decision": "approve"}, headers=web,
        )
        assert status == 200
        first_final = _wait_job(port, decided["data"]["receipt"]["jobId"], web)
        assert first_final["state"] == "failed"
        assert first_final["progress"]["reviewRecovery"]["mayDoubleCharge"] is True

        # Resume without ackDoubleCharge MUST still be blocked with 409 charge_unknown
        status, blocked = _raw_http(
            port, "POST", "/api/desk/run/footage.draft",
            body={**req, "resume": True}, headers=web,
        )
        assert status == 409 and blocked["error"]["code"] == "charge_unknown"
        assert blocked["error"]["reviewRecovery"]["mayDoubleCharge"] is True


def test_check_cli_command_with_fake_codex(tmp_path, fake_clis):
    folder = tmp_path / "sample-pics"
    folder.mkdir()
    Image.new("RGB", (64, 64), (100, 120, 140)).save(folder / "one.jpg", "JPEG")
    Image.new("RGB", (64, 64), (200, 80, 60)).save(folder / "two.png", "PNG")
    env = os.environ.copy()
    env["PYTHONPATH"] = f"{SCRIPTS}{os.pathsep}{ROOT}"
    completed = subprocess.run(
        [sys.executable, "-m", "media_ops.footage_models", "--check", str(folder)],
        env=env,
        text=True,
        capture_output=True,
        timeout=15,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert "one.jpg -> Codex画面_item-001" in completed.stdout
    assert "two.png -> Codex画面_item-002" in completed.stdout
    assert "使用：Codex" in completed.stdout


def test_run_look_draft_hashes_outside_plan_lock(tmp_path, monkeypatch, fake_clis):
    from threading import Event
    from types import SimpleNamespace
    from media_ops import rename_media_file as naming
    from studio.desk.sessions import _locked
    from studio.inbox_manifest import _cache

    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(tmp_path / "media"))
    state_dir = tmp_path / "state"
    scan_id = "6" * 64
    batch_id, rows = _write_scan_photos(tmp_path / "media-lock", scan_id, 1)
    plan_id = naming._plan_id_for_value({"scanId": scan_id, "batchId": batch_id})
    plan_path = _cache("names-" + plan_id + ".json")
    expected_sha = rows[0]["sha256"]
    target_path = Path(rows[0]["absolute_path"])

    entered = Event()
    release = Event()
    orig_sha = naming.file_sha256

    def slow_sha(path):
        if Path(path) == target_path and not entered.is_set():
            entered.set()
            assert release.wait(5), "release event never fired"
        return orig_sha(path)

    monkeypatch.setattr(naming, "file_sha256", slow_sha)

    with _live_studio(state_dir) as (_, app, port, web):
        progress = []
        desk_exec = {
            "ask_id": "a" * 64,
            "execution_id": "exec-lock-test",
            "job_id": "desk-lock-test",
            "report_progress": lambda **kw: progress.append(kw),
            "should_stop": lambda: False,
        }
        ctx = SimpleNamespace(app=app, headers={})
        value = {"scanId": scan_id, "batchId": batch_id, "look": True}
        outcome = {}

        def runner():
            outcome["result"] = naming._run_look_draft(ctx, value, desk_exec)

        worker = Thread(target=runner)
        worker.start()
        try:
            assert entered.wait(5), "slow file_sha256 was not called"
            acquired = Event()
            lock_err = []

            def grab_lock():
                try:
                    with _locked(plan_path):
                        acquired.set()
                except Exception as exc:  # pragma: no cover
                    lock_err.append(exc)

            probe = Thread(target=grab_lock)
            probe.start()
            probe.join(timeout=2.0)
            assert not lock_err, lock_err
            assert acquired.is_set(), "plan_path lock was still held during file_sha256!"
        finally:
            release.set()
            worker.join(timeout=15)

        status, body = outcome["result"]
        assert status == 200, body
        assert body["data"]["names"][0]["picture"] == "Codex画面_asset-1"
        assert expected_sha


def test_missing_source_file_returns_409_stale_batch(tmp_path, monkeypatch, fake_clis):
    from types import SimpleNamespace
    from media_ops import rename_media_file as naming
    from studio.desk.sessions import DeskError

    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(tmp_path / "media"))
    state_dir = tmp_path / "state"
    scan_id = "7" * 64
    batch_id, rows = _write_scan_photos(tmp_path / "media-missing", scan_id, 1)
    missing_path = Path(rows[0]["absolute_path"])

    # _review_payload must raise 409 stale_batch when source disappears
    missing_path.unlink()
    with pytest.raises(DeskError) as payload_exc:
        naming._review_payload({"row": rows[0]}, "")
    assert payload_exc.value.status == 409
    assert payload_exc.value.code == "stale_batch"
    assert str(payload_exc.value) == "原片有变化，请重新读取。"

    # _run_look_draft must also raise 409 stale_batch (not 500)
    with _live_studio(state_dir) as (_, app, _, _):
        desk_exec = {
            "ask_id": "b" * 64,
            "execution_id": "exec-missing-test",
            "job_id": "desk-missing-test",
            "report_progress": lambda **kw: None,
            "should_stop": lambda: False,
        }
        ctx = SimpleNamespace(app=app, headers={})
        with pytest.raises(DeskError) as draft_exc:
            naming._run_look_draft(ctx, {"scanId": scan_id, "batchId": batch_id, "look": True}, desk_exec)
        assert draft_exc.value.status == 409
        assert draft_exc.value.code == "stale_batch"
        assert str(draft_exc.value) == "原片有变化，请重新读取。"


def test_browser_set_model_drawer_and_quota_approval_modal(tmp_path, monkeypatch, fake_clis):
    from scripts.qa.capture_nfd_gallery import _resolve_browser_executable, _resolve_node_and_playwright

    try:
        node, pw_module = _resolve_node_and_playwright()
        browser_exec = _resolve_browser_executable()
    except Exception:
        pytest.skip("Playwright browser not available in this environment")

    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(tmp_path / "media"))
    state_dir = tmp_path / "state"
    evidence_dir = Path.home() / ".photo-content-os" / "evidence" / "f36"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    r7_evidence_dir = Path.home() / ".photo-content-os" / "evidence" / "pdesk-r7-f36"
    r7_evidence_dir.mkdir(parents=True, exist_ok=True)
    write_json_atomic(fake_clis["claude_state"], {"logged_in": False, "mode": "ok"})

    script = r"""
    const assert = require('node:assert/strict');
    const fs = require('node:fs');
    const path = require('node:path');
    const {chromium} = require(process.env.PW_MODULE);
    const origin = process.env.STUDIO_URL;
    const cookieName = process.env.COOKIE_NAME;
    const cookieValue = process.env.COOKIE_VALUE;
    const outDir = process.env.EVIDENCE_DIR;
    const r7OutDir = process.env.R7_EVIDENCE_DIR;
    const claudeStatePath = process.env.CLAUDE_STATE;

    const saveShot = async (page, name) => {
      const buf = await page.screenshot();
      fs.writeFileSync(path.join(outDir, name), buf);
      fs.writeFileSync(path.join(r7OutDir, name), buf);
    };

    (async () => {
      const browser = await chromium.launch({
        headless: true,
        executablePath: process.env.CHROME_EXEC || undefined,
      });
      const errors = [];
      try {
        const context = await browser.newContext({viewport: {width: 1440, height: 900}});
        await context.addCookies([{
          name: cookieName,
          value: cookieValue,
          url: origin,
          httpOnly: true,
          sameSite: 'Strict',
        }]);
        const page = await context.newPage();
        page.on('pageerror', e => errors.push(String(e)));

        await page.goto(origin + '/#view=settings');
        await page.locator('[data-card="model"] button').first().click();
        const sheet = page.locator('[data-sheet="model"]');
        await sheet.waitFor({state: 'visible'});
        await sheet.locator('[data-toggle-model-picker]').click();
        await sheet.locator('[data-model-picker]').waitFor({state: 'visible'});
        await sheet.locator('[data-choose-model="codex_cli"]').waitFor({state: 'visible'});

        const claudeBtn = sheet.locator('[data-choose-model="claude_cli"]');
        assert.equal(await claudeBtn.isDisabled(), true, 'unlogged Claude card must be disabled');
        const disabledOpacity = await claudeBtn.evaluate(el => getComputedStyle(el).opacity);
        assert.equal(disabledOpacity, '1', 'disabled model card must keep opacity 1');
        const pickerText = await sheet.innerText();
        assert(pickerText.includes('这台电脑已登录'), 'missing ready status');
        assert(pickerText.includes('装了，没登录'), 'missing not logged in status');
        assert(pickerText.includes('claude') && pickerText.includes('再查一次'), 'missing actionable help');
        assert(pickerText.includes('都用你自己的额度，不另外扣钱'), 'missing quota footnote');
        assert(!pickerText.includes('当前使用'), 'draft uses check icon, not 当前使用 pill');
        assert(!pickerText.includes('openai_compatible'), 'must not draw custom API providers');
        assert.equal(await sheet.locator('.model-opt.is-active .model-opt-check').count(), 1);
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
        await saveShot(page, 'set-model-pick-1440.png');

        // Mobile 390px set-model drawer: ALL visible button hit-areas (including ::after) >= 40px
        await page.setViewportSize({width: 390, height: 844});
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
        const small = await sheet.locator('button:visible').evaluateAll(els =>
          els.map(el => {
            const r = el.getBoundingClientRect();
            const cs = getComputedStyle(el);
            const after = getComputedStyle(el, '::after');
            const hasAfterHit = cs.position !== 'static'
              && after.content !== 'none'
              && after.display !== 'none'
              && after.pointerEvents !== 'none'
              && after.position === 'absolute';
            let hitH = r.height;
            if (hasAfterHit) {
              const afterH = parseFloat(after.height);
              if (Number.isFinite(afterH) && afterH > hitH) hitH = afterH;
              const top = parseFloat(after.top);
              const bottom = parseFloat(after.bottom);
              if (Number.isFinite(top) && Number.isFinite(bottom)) {
                const span = r.height - Math.min(0, top) - Math.min(0, bottom);
                if (span > hitH) hitH = span;
              }
            }
            return {
              t: el.textContent.trim(),
              w: Math.round(r.width),
              h: Math.round(r.height),
              hitH: Math.round(hitH),
            };
          }).filter(x => x.w <= 0 || x.h <= 0 || x.hitH < 40)
        );
        assert.deepEqual(small, [], 'mobile sheet button hit-areas must be >= 40px: ' + JSON.stringify(small));
        await saveShot(page, 'set-model-pick-390.png');

        // Enable Claude login -> recheck -> switch -> shows 下一次看图就用它
        fs.writeFileSync(claudeStatePath, JSON.stringify({logged_in: true, mode: 'ok'}));
        await sheet.locator('[data-recheck-model]').click();
        await page.waitForFunction(() => !document.querySelector('[data-choose-model="claude_cli"]').disabled);
        await claudeBtn.click();
        await page.waitForFunction(() => document.querySelector('.model-note.ok')?.textContent === '下一次看图就用它');
        assert.equal(await sheet.locator('[data-recheck-model]').count(), 0, 'hide recheck button when both models are ready');
        await page.setViewportSize({width: 1440, height: 900});
        await saveShot(page, 'set-model-switched-1440.png');
        await page.setViewportSize({width: 390, height: 844});
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
        await saveShot(page, 'set-model-switched-390.png');

        // Approval modal with billing='quota' at 1440 and 390
        await page.evaluate(async () => {
          const mod = await import('/ui/approval.js');
          window._quotaAskPromise = mod.withApproval(
            async () => new Response(JSON.stringify({
              ok: false,
              askId: 'a'.repeat(64),
              ask: {op: 'footage.draft', via: 'Codex', billing: 'quota', frames: 3, calls: 1, cap: 0},
              error: {code: 'approval_required', message: '请确认'},
            }), {status: 428, headers: {'Content-Type': 'application/json'}}),
            {csrf: 'test'}
          ).catch(() => null);
        });
        const dialog = page.locator('dialog[data-design-id="home-approve-desk"]');
        await dialog.waitFor({state: 'visible'});
        const modalText = await dialog.innerText();
        assert(modalText.includes('用你的 Codex 额度，不另外扣钱'), 'must show quota copy: ' + modalText);
        assert(!modalText.includes('不花钱'), 'quota modal must not say 不花钱');
        assert(!modalText.includes('1 毛钱') && !modalText.includes('元'), 'quota modal must not show price');
        await saveShot(page, 'approval-quota-1440.png');

        await page.setViewportSize({width: 390, height: 844});
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
        await saveShot(page, 'approval-quota-390.png');
        assert.deepEqual(errors, [], 'page errors: ' + errors.join('; '));
      } finally {
        await browser.close();
      }
    })();
    """
    env = os.environ.copy()
    env.update({
        "PW_MODULE": str(pw_module),
        "CHROME_EXEC": str(browser_exec or ""),
        "EVIDENCE_DIR": str(evidence_dir),
        "R7_EVIDENCE_DIR": str(r7_evidence_dir),
        "CLAUDE_STATE": str(fake_clis["claude_state"]),
    })
    with _live_studio(state_dir) as (_, _, port, web):
        cookie_name, cookie_value = web["Cookie"].split("=", 1)
        env["STUDIO_URL"] = f"http://127.0.0.1:{port}"
        env["COOKIE_NAME"] = cookie_name
        env["COOKIE_VALUE"] = cookie_value
        completed = subprocess.run(
            [str(node), "-e", script],
            env=env,
            text=True,
            capture_output=True,
            timeout=60,
            check=False,
        )
        assert completed.returncode == 0, completed.stderr + "\n" + completed.stdout
