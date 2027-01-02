"""Exercise the public command as a fresh process with no plugin installed."""
import json
import os
import subprocess
import sys


def test_cli_roundtrip(tmp_path):
    def people(*args):
        process = subprocess.run([sys.executable, "-m", "studio.desk.cli", "people", *args],
                                 env=dict(os.environ, HOME=str(tmp_path)), capture_output=True,
                                 text=True, check=True, timeout=20)
        return json.loads(process.stdout)["data"]

    pid = people("add", "云团")["id"]
    people("link", "常客01", pid)
    people("event", "a", "--from", "2026-06-20", "--title", "练习")
    people("tag", "image-local", "--event", "a", "--people", "me:lead,常客01:lead")
    people("relation", "add", pid, "同学", "--from", "2024-09")
    before = people("show", "image-local")
    people("relation", "switch", pid, "同事", "--end", "同学", "--from", "2026-07")
    assert people("show", "image-local") == before
    people("confirm", pid)
    people("tag", "image-local", "--event", "a", "--people", "me:lead")
    assert not any(r["type"] in {"meeting", "withdraw"} for r in
                   map(json.loads, people("export")["content"].splitlines()))
    table = people("export", "--format", "csv")["content"]
    assert "云团" in table and "同学" in table and "同事" in table
    assert not people("pending", "--to", "absent")["items"][-1].get("basis")
