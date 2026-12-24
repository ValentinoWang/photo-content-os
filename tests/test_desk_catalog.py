"""Verify the real Studio desk catalog covers static run() ops and declared slots."""
from __future__ import annotations

from copy import deepcopy
import re
from threading import Thread

import pytest

from studio.constants import STATIC_ROOT
from studio.desk import cli
from studio.server import serve

_LITERAL_RUN_RE = re.compile(
    r"""(?<!\w)(?:(?:ctx\.)?run|scopedRun)\s*\(\s*(['"])([A-Za-z0-9_][A-Za-z0-9_.-]*)\1\s*[,)]"""
)


def _static_run_ops() -> dict[str, set[str]]:
    ops: dict[str, set[str]] = {}
    for path in sorted(STATIC_ROOT.rglob("*.js")):
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(STATIC_ROOT).as_posix()
        for match in _LITERAL_RUN_RE.finditer(text):
            ops.setdefault(match.group(2), set()).add(rel)
    return ops


def _check_catalog(catalog: dict, static_ops: dict[str, set[str]]) -> None:
    operations = catalog["operations"]
    registered = {item["op"] for item in operations}
    missing_ops = {op: sorted(files) for op, files in sorted(static_ops.items()) if op not in registered}
    assert not missing_ops, f"前端调用了未登记的制作台操作: {missing_ops}"

    missing_slots = []
    for item in operations:
        for slot in item.get("slots", ()):
            module = slot.get("module")
            if not isinstance(module, str) or not module or "/" in module or ".." in module:
                missing_slots.append((item["op"], module))
                continue
            target = STATIC_ROOT / "pages" / f"{module}.js"
            if not target.is_file():
                missing_slots.append((item["op"], target.relative_to(STATIC_ROOT).as_posix()))
    assert not missing_slots, f"目录里登记的页面槽找不到模块文件: {missing_slots}"


def test_real_studio_catalog_covers_static_ops_and_slots(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCAL_MEDIA_ROOT", str(tmp_path / "media"))
    monkeypatch.setenv("MUSIC_LIBRARY_ROOT", str(tmp_path / "music"))
    static_ops = _static_run_ops()
    assert "status" in static_ops

    server = serve(state_dir=tmp_path / "state", host="127.0.0.1", port=0)
    worker = Thread(target=server.serve_forever, args=(0.02,))
    worker.start()
    try:
        port = server.server_port
        status_code, catalog = cli._request(port, "/api/desk/catalog")
        assert status_code == 200
        _check_catalog(catalog, static_ops)

        # Proof that the check catches a dropped registration or missing slot module.
        dropped = deepcopy(catalog)
        dropped["operations"] = [item for item in dropped["operations"] if item["op"] != "status"]
        with pytest.raises(AssertionError, match="status"):
            _check_catalog(dropped, static_ops)

        broken_slot = deepcopy(catalog)
        broken_slot["operations"][0].setdefault("slots", []).append(
            {"screen": "home", "name": "missing", "module": "missing-slot-module"}
        )
        with pytest.raises(AssertionError, match="missing-slot-module"):
            _check_catalog(broken_slot, static_ops)

        # Confirm the real home status endpoint responds cleanly for a browser session.
        session = server.desk_sessions
        cookie = session.exchange(session.link.split("#")[1]).split(";")[0]
        csrf = cli._request(port, "/api/bootstrap")[1]["csrfToken"]
        code, payload = cli._request(
            port,
            "/api/desk/run/status",
            body={},
            headers={"X-Content-OS-CSRF": csrf, "Cookie": cookie, "Origin": session.origin},
        )
        assert code == 200, payload
        assert payload["ok"] is True
        assert payload["data"]["studioRunning"] is True
        assert isinstance(payload["data"]["groups"], list)
    finally:
        server.shutdown()
        worker.join()
        server.server_close()
