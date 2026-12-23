"""Read the current inbox manifest within an absolute workspace."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from studio.constants import INBOX_MANIFEST_RELATIVE_PATH


class InboxManifestError(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def read_inbox_manifest(workspace: Path) -> tuple[dict, str]:
    workspace = Path(workspace)
    if not workspace.is_absolute():
        raise InboxManifestError("path_invalid")
    try:
        root = workspace.resolve()
        path = (root / INBOX_MANIFEST_RELATIVE_PATH).resolve()
        path.relative_to(root)
    except (ValueError, RuntimeError) as exc:
        raise InboxManifestError("path_invalid") from exc
    except OSError as exc:
        raise InboxManifestError("read_failed") from exc
    try:
        raw = path.read_bytes()
    except FileNotFoundError as exc:
        raise InboxManifestError("missing") from exc
    except OSError as exc:
        raise InboxManifestError("read_failed") from exc
    try:
        manifest = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as exc:
        raise InboxManifestError("malformed_json") from exc
    if not isinstance(manifest, dict):
        raise InboxManifestError("malformed_root")
    return manifest, hashlib.sha256(raw).hexdigest()
