"""Package constants for studio.roughcut."""

from __future__ import annotations

import json
from pathlib import Path

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[2]
AUDIO_TRANSCRIPT = Draft202012Validator(
    json.loads((ROOT / "schemas/audio-transcript.schema.json").read_text(encoding="utf-8"))
)
