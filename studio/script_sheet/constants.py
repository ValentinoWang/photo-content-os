"""Shared constants for the script sheet layer."""
from __future__ import annotations

SCRIPT_DOC = "script"
BOARD_DOC = "storyboard"
PAGES = ("script", "board", "plan")

DESK_OWN_FOOTAGE_WITHDRAWN_MESSAGE = "这段素材已撤回"
DESK_OWN_FOOTAGE_SUPERSEDED_MESSAGE = "这段素材已换新版"
DESK_OWN_FOOTAGE_OUT_OF_RANGE_MESSAGE = "选的这段超出片长"
DESK_OWN_FOOTAGE_OFFLINE_MESSAGE = "素材盘没插上"
DESK_OWN_FOOTAGE_CONFIG_UNREADABLE_MESSAGE = "素材盘的记录读不了"
DESK_OWN_FOOTAGE_UNREGISTERED_MESSAGE = "这块盘还没登记"
DESK_OWN_FOOTAGE_MISSING_MESSAGE = "原片不在这台电脑"
DESK_OWN_FOOTAGE_INVALID_MESSAGE = "选的这段读不出来"
DESK_OWN_FOOTAGE_KEYS = frozenset({"fingerprint", "startMs", "endMs", "title"})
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

# Planning Desk footage text CLI contract (mediapilot >= 0.5.0).
FOOTAGE_CAPABILITY = "footage_text_v1"
FOOTAGE_DEFAULTS_CAPABILITY = "footage_defaults_v1"
FOOTAGE_DEFAULTS_COMMAND = ("footage", "defaults")
DESK_WHOAMI_COMMAND = ("whoami", "--studio")
# Planning Desk phone photos CLI contract (mediapilot >= 0.6.0).
PHOTOS_CAPABILITY = "desk_photos_v1"
PHOTO_SOURCE_CAPABILITY = "desk_photo_source_v1"
PHOTO_PEOPLE_CAPABILITY = "desk_photo_people_v1"
PHOTO_NAMING_CAPABILITY = "desk_photo_naming_v1"
PHOTO_FOUR_TIERS_CAPABILITY = "desk_photo_four_tiers_v1"
FOOTAGE_VERSION_TIMEOUT_SECONDS = 10.0
FOOTAGE_LIST_TIMEOUT_SECONDS = 10.0
FOOTAGE_DEFAULTS_TIMEOUT_SECONDS = 10.0
DESK_WHOAMI_TIMEOUT_SECONDS = 10.0
FOOTAGE_SEND_TIMEOUT_SECONDS = 110.0
FOOTAGE_WITHDRAW_TIMEOUT_SECONDS = 60.0
FOOTAGE_SHOW_TIMEOUT_SECONDS = 20.0
FOOTAGE_RECONCILE_TIMEOUT_SECONDS = 8.0
FOOTAGE_RECONCILE_COOLDOWN_SECONDS = 60.0
FOOTAGE_LINK_CACHE_TTL_SECONDS = 60.0
FOOTAGE_LINK_SHORT_TTL_SECONDS = 5.0
FOOTAGE_LINK_LONG_TTL_STATES = frozenset({"ready", "unsupported"})
FOOTAGE_LINK_STATES = ("ready", "unlinked", "offline", "unsupported")
FOOTAGE_SEND_RESULTS = frozenset({"created", "replaced", "unchanged"})
FOOTAGE_ALLOWED_ORIENTATIONS = frozenset({"横屏", "竖屏", "方形"})
FOOTAGE_DEFAULTS_BOOL_KEYS = ("autoSend", "withThumb", "autoPick", "creatorsMayEdit")
FOOTAGE_DEFAULTS_KEYS = frozenset({*FOOTAGE_DEFAULTS_BOOL_KEYS, "skipWords"})
FOOTAGE_UNLINKED_CODES = frozenset({
    "unauthenticated",
    "unauthorized",
    "auth_expired",
    "token_expired",
    "expired",
    "revoked",
    "unpaired",
    "pairing_revoked",
    "not_logged_in",
    "footage_studio_required",
})
FOOTAGE_AUTH_DENIED_CODES = frozenset({
    "forbidden",
    "scope_denied",
    "denied",
    "permission_denied",
    "access_denied",
})
FOOTAGE_UNSUPPORTED_CODES = frozenset({
    "unknown_command",
    "unsupported_operation",
    "operation_not_allowed",
    "handler_missing",
    "not_implemented",
    "command_not_found",
    "unknown_subcommand",
    "unsupported",
    "desk_unsupported",
})
FOOTAGE_PROCESSING_CODES = frozenset({
    "pending",
    "in_progress",
    "request_in_progress",
    "processing",
    "needs_user",
    "cost_approval_required",
})
FOOTAGE_RATE_LIMITED_CODES = frozenset({
    "rate_limited",
    "too_many_requests",
})
FOOTAGE_TIMEOUT_CODES = frozenset({
    "timeout",
})
FOOTAGE_OFFLINE_CODES = frozenset({
    "timeout",
    "retry_later",
    "rate_limited",
    "too_many_requests",
    "upstream_unavailable",
    "network_error",
    "connection_error",
    "service_unavailable",
})
FOOTAGE_REFUSED_CODES = frozenset({
    "footage_other_computer",
    "footage_too_large",
    "footage_upload_gone",
    "invalid_arguments",
})
FOOTAGE_NOT_FOUND_CODES = frozenset({
    "not_found",
    "trip_not_found",
    "footage_not_found",
    "already_withdrawn",
})
