"""Shared constants for the script sheet layer."""
from __future__ import annotations

SCRIPT_DOC = "script"
PAGES = ("script", "board", "plan")
CHARS_PER_SECOND = 5.1
LINK_STATES = ("same", "waiting", "both_changed", "local_only")
AI_STATES = ("off", "idle", "running", "ask", "cap", "done", "stopped", "failed")
REF_KINDS = ("brief", "link", "image")
SEGMENT_ID_PREFIX = "sg_"
SEGMENT_ID_BYTES = 5  # 10 hex chars

MAX_SEGMENT_CHARS = 50_000
MAX_SEGMENTS = 500
DISPLAY_TIMEZONE = "Asia/Taipei"
EMPTY_SCRIPT_CODE = "empty_script"
EMPTY_SCRIPT_MESSAGE = "至少留一段。"

DESK_SHEET_MODULE = "studio.script_sheet.desk_sheet"
OPTIONAL_PART_MODULES = (
    "studio.script_sheet.ai",
    "studio.script_tables.storyboard",
    "studio.script_tables.edit_plan",
)
EXTENSION_MODULES = (
    DESK_SHEET_MODULE,
    *OPTIONAL_PART_MODULES,
    "studio.speech",
    "studio.direct.music_choice",
    "studio.direct.film",
)

STEP_DEFAULTS = (
    ("script", "口播稿"),
    ("takes", "录好了放进来"),
    ("first", "放好就自动剪"),
    ("edit", "还没开始"),
    ("film", "还没出片"),
)
