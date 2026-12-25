"""Package constants for studio.roughcut."""

from __future__ import annotations

import json
from pathlib import Path

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[2]
AUDIO_TRANSCRIPT = Draft202012Validator(
    json.loads((ROOT / "schemas/audio-transcript.schema.json").read_text(encoding="utf-8"))
)

FILM_SOURCE_KINDS = frozenset({"manual", "direct", "native"})
FILM_SOURCE_LABELS = {
    "manual": "你自己放进来的",
    "direct": "脚本直出",
    "native": "导出",
}
FILM_LEDGER_FILENAME = "films.json"
FILM_LOCK_FILENAME = "films.lock"
FILM_VERSIONS_DIRNAME = "versions"
FILM_FILENAME = "film.mp4"
FILM_POSTER_FILENAME = "poster.jpg"
FILM_MEDIA_URL_PREFIX = "/api/review/pieces"
FILM_MAX_BYTES = 4 * 1024**3
FILM_PREVIEW_MAX_BYTES = 20_000_000
FILM_REFINE_JOURNAL_FILENAME = "video-refine.json"
FILM_REFINE_JOURNAL_MAX_BYTES = 64_000
FILM_SUBMIT_DIRNAME = "film-submit"
FILM_SUBMIT_LOCK_FILENAME = "submit.lock"
FILM_SUBMIT_RECEIPT_FILENAME = "receipt.json"
FILM_SUBMIT_RETURNED_FILENAME = "returned.mp4"
FILM_SUBMIT_PREVIEW_FILENAME = "preview.mp4"
FILM_SUBMIT_PAYLOAD_FILENAME = "payload.json"
FILM_DELIVER_STATES = frozenset({"none", "ready", "sending", "waiting", "delivered", "failed"})
FILM_AV_OFFSET_LIMIT_SECONDS = 0.1
FILM_SUBTITLE_MIN_BOTTOM_RATIO = 0.8
FILM_SUBTITLE_MAX_BOTTOM_RATIO = 1.0
FILM_SUBTITLE_MAX_BYTES = 200_000
FILM_COPY_CHUNK_BYTES = 1024 * 1024
FILM_FFMPEG_TIMEOUT_SECONDS = 1800
FILM_SHA256_LEN = 64
FILM_STATE_PENDING = "pending_check"
FILM_STATE_CHECKING = "checking"
FILM_STATE_READY = "ready"
FILM_STATE_FAILED = "check_failed"
FILM_CHECK_ORDER = ("sound", "picture", "duration", "cuts", "subtitles")
FILM_CHECK_TITLES = {
    "sound": "声音",
    "picture": "画面",
    "duration": "时长",
    "cuts": "剪点",
    "subtitles": "字幕",
}
FILM_CHECK_ERROR_TEXT = {
    "output_decode_failed": "成片画面或声音解不开，请重新导出",
    "output_probe_failed": "成片信息读不到，文件可能不完整",
    "video_track_missing": "成片里没有画面轨",
    "audio_track_missing": "成片里没有声音轨",
    "av_duration_mismatch": "画面和声音时长对不上",
    "frame_count_mismatch": "成片帧数和工程对不上",
    "duration_mismatch": "成片时长和工程对不上",
    "fps_mismatch": "成片帧率和工程对不上",
    "dimensions_mismatch": "成片分辨率和原片不一致",
    "track_count_mismatch": "音视频轨数量和预期不一致",
    "input_hash_mismatch": "原片内容已经变了，请重新核对",
    "input_unreadable": "原片读不到，请确认文件夹可访问",
    "output_equals_input": "成片和原片是同一个文件",
    "subtitle_missing": "工程里没有字幕记录",
    "subtitle_position_invalid": "字幕位置不在画面下方五分之一内",
    "subtitle_privacy_rejected": "字幕里混进了本机路径或无效字符",
    "black_frames_detected": "检测到黑屏画面",
    "plan_unreadable": "对应方案没读到，这一项没核对",
    "plan_clips_mismatch": "多素材片段数量和方案对不上",
    "plan_cuts_mismatch": "口播剪点数量和记录对不上",
    "plan_subtitles_mismatch": "口播字幕句数和记录对不上",
    "plan_shots_mismatch": "直出镜头数量和分镜对不上",
    "plan_narration_missing": "直出成片缺少配音信息",
    "plan_narration_mismatch": "直出配音时长和成片对不上",
}
