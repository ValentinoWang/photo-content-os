"""Typed data shapes for scripts.creative modules."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal, TypedDict

# Shared JSON object mapping alias for open-ended metadata blobs (frontmatter, creator context).
JsonObject = Mapping[str, object]


# --- roughcut_capabilities.py ---
class CapabilityCell(TypedDict):
    mode: Literal["auto", "manual"]
    support: str
    reason: str | None


class EditorChoice(TypedDict):
    editor: str
    method: str


class EditorCapabilities(TypedDict):
    editor: str
    method: str
    can_generate: bool
    block_reason: str | None
    techniques: Mapping[str, CapabilityCell]
    swap: CapabilityCell


# --- audio_plan.py & render_preview.py ---
class AudioOperation(TypedDict):
    path: str
    value: object
    message: str


class AudioSourceFact(TypedDict):
    has_audio: bool
    duration_sec: float


class GainFactor(TypedDict):
    kind: Literal["base_and_fade", "duck", "loop_cut_in", "loop_cut_out"]
    points: list[list[float]]


class GainEnvelope(TypedDict):
    interpolation: str
    factors: list[GainFactor]


class DuckRegion(TypedDict, total=False):
    start_sec: float
    end_sec: float
    ramp_sec: float
    gain: float
    duck_to: float


class SpeechRegion(TypedDict):
    start_sec: float
    end_sec: float


class AudioSegment(TypedDict, total=False):
    id: str
    kind: Literal["clip", "bed", "music"]
    source: str
    timeline_start_sec: float
    timeline_end_sec: float
    source_start_sec: float
    source_end_sec: float
    volume: float
    fade_in_sec: float
    fade_out_sec: float
    duck_regions: list[DuckRegion]
    gain_envelope: GainEnvelope
    slot: int


class AudioPlan(TypedDict, total=False):
    schema_version: str
    duration_sec: float
    source_validation: str
    segments: list[AudioSegment]
    muted_slots: list[int]


class EDLClip(TypedDict, total=False):
    slot: int
    time_range: str
    source_file: str
    candidate_files: list[str]
    source_start_sec: float
    speed: float
    volume: float
    audio_mute: bool
    audio_lead_sec: float
    audio_tail_sec: float
    audio_fade_in_sec: float
    audio_fade_out_sec: float


class EDLDocument(TypedDict, total=False):
    schema_version: str
    doc_type: str
    clips: list[EDLClip]
    audio_beds: list[JsonObject]
    music: list[JsonObject]
    subtitles: list[JsonObject]
    missing_materials: list[JsonObject]


class PreviewPrivacy(TypedDict):
    raw_media_upload: bool
    local_execution_only: bool


class PreviewClipRecord(TypedDict):
    slot: int
    source: str
    source_start_sec: float
    duration_sec: float
    timeline_start_sec: float
    timeline_end_sec: float


class PreviewRenderPlan(TypedDict):
    schema_version: str
    mode: Literal["mixed_roughcut"]
    audio_plan: AudioPlan
    project_ref: str
    output_name: str
    clips: list[PreviewClipRecord]
    command: list[str]
    privacy: PreviewPrivacy


# --- llm_evidence_context / generate_ai_prompt / match_materials / generate_storyboard ---
class ManifestItem(TypedDict, total=False):
    media_id: str
    id: str
    relative_path: str
    filename: str
    media_type: str
    source_type: str
    lifecycle: str
    analysis_eligible: bool
    duration_sec: float | None
    width: int | None
    height: int | None
    has_audio: bool | None
    live_photo_status: Literal["complete_heic_mov_xmp", "heic_mov_missing_xmp"] | None
    live_photo_role: str | None
    quality_flags: list[str]
    raw_decision_tokens: list[str]
    decision_notes: list[str]
    keyframes: list[str]
    transcript_path: str | None


class ManifestDocument(TypedDict, total=False):
    items: list[ManifestItem]


class KeyframeEvidence(TypedDict):
    evidence_ref: str
    path: str


class TranscriptSegment(TypedDict, total=False):
    evidence_ref: str
    start_sec: float | None
    end_sec: float | None
    text: str


class SimilarityPair(TypedDict):
    distance: int
    left: str
    right: str


class ContextEvidenceItem(TypedDict, total=False):
    media_id: str | None
    relative_path: str | None
    filename: str | None
    media_type: str | None
    source_type: str | None
    lifecycle: str | None
    analysis_eligible: bool | None
    duration_sec: float | None
    width: int | None
    height: int | None
    has_audio: bool | None
    quality_flags: list[str]
    raw_decision_tokens: list[str]
    decision_notes: list[str]
    keyframes: list[KeyframeEvidence] | list[str]
    transcript_segments: list[TranscriptSegment]
    summary: str


class StoryboardLlmOutput(TypedDict, total=False):
    storyboard_markdown: str
    edl_json: EDLDocument


# --- generate_ai_edit_log.py ---
class FFprobeSummary(TypedDict):
    path: str
    ffprobe: JsonObject


class EditLogContext(TypedDict):
    project_package: str
    output_path: str
    project_id: object
    idea_id: object
    generation_model: str
    generation_reasoning: str
    creator_context: JsonObject
    existing_edit_log_markdown: str
    project_index_markdown: str
    material_match_report_markdown: str
    script_markdown: str
    storyboard_markdown: str
    edit_decision_list_json: str
    local_assets_markdown: str
    jianying_draft_plan_json: str
    native_import_pack_result_yaml: str
    roughcut_review_markdown: str
    other_materials_plan_json: str
    other_materials_pack_result_yaml: str
    other_materials_review_markdown: str
    human_notes_markdown: str
    output_video_probe: FFprobeSummary | Mapping[str, object]


# --- spoken_edit.py ---
class WordTiming(TypedDict, total=False):
    text: str
    start: float
    end: float


class SpokenSegment(TypedDict, total=False):
    confidence: float | None
    text: str
    start_sec: float
    end_sec: float
    speaker: str | None
    precision: str
    words: list[WordTiming]


class TranscriptDocument(TypedDict, total=False):
    schema_version: str
    text: str
    status: Literal["ok", "pending", "empty"]
    media_id: str
    audio_ref: str
    provider: str
    model: str
    language: str | None
    precision: str
    auto_cut_allowed: bool
    segments: list[SpokenSegment]
    words: list[WordTiming]


class TimeRange(TypedDict):
    start: float
    end: float


class EditCandidate(TypedDict, total=False):
    type: str
    start: float
    end: float
    duration: float
    evidence_text: str
    confidence: float
    reason: str
    needs_review: bool
    auto_cut_allowed: bool
    cut: TimeRange | None
    basis: str
    precision: str
    matched_text: str
    repeated_at: TimeRange
    animation_id: str
    match_index: int
    match_count: int
    ambiguous: bool
    sentence_index: int
    script_text: str
    detected_range: TimeRange
    threshold_db: float
    min_duration: float


class AnimationSpec(TypedDict):
    animation_id: str
    spoken_text: str


class UnmatchedAnimation(TypedDict):
    animation_id: str
    spoken_text: str
    reason: str


class AlignmentSentenceRow(TypedDict, total=False):
    sentence_index: int
    text: str
    status: Literal["matched", "missing"]
    start: float
    end: float


class MissingSentenceRow(TypedDict):
    sentence_index: int
    text: str


class ScriptAlignmentReceipt(TypedDict, total=False):
    mode: Literal["transcript_only", "script"]
    notice: str
    reason: str
    threshold: float
    alignment_rate: float
    work_id: str | None
    work_revision: int | None
    script_version: int | None
    version_basis: str | None
    script_sha256: str | None
    sentences: list[AlignmentSentenceRow]
    missing_sentences: list[MissingSentenceRow]


class SpokenHandoff(TypedDict, total=False):
    mxHandoff: JsonObject
    identity: JsonObject
    script: str
    documentRef: JsonObject


class EditSuggestionsParameters(TypedDict):
    silence_threshold_db: float
    min_silence_duration: float
    max_repeat_gap: float
    min_repeat_chars: int
    min_script_alignment: float


class EditSuggestionsPayload(TypedDict):
    schema_version: str
    status: Literal["candidate"]
    source_sha256: str
    media_id: str
    duration: float
    precision: str
    auto_cut_allowed: bool
    script_alignment: ScriptAlignmentReceipt
    transcript_sha256: str
    parameters: EditSuggestionsParameters
    suggestions: list[EditCandidate]
    unmatched_animations: list[UnmatchedAnimation]


# --- review_output_video.py ---
class DependencyStatus(TypedDict):
    ffmpeg_available: bool
    ffprobe_available: bool
    errors: list[str]
    warnings: list[str]


class FFprobeResult(TypedDict, total=False):
    path: str
    duration_sec: float
    width: int | None
    height: int | None
    fps: float | None
    video_codec: str | None
    audio_codec: str | None
    video_bitrate: int | None
    audio_bitrate: int | None
    audio_sample_rate: int | None
    audio_channels: int | None
    has_video: bool
    has_audio: bool
    format_name: str | None
    file_size_bytes: int | None


class CheckEntry(TypedDict):
    check: str
    status: Literal["passed", "failed", "unknown"]
    error_codes: list[str]
    details: JsonObject


class OutputCheckReport(TypedDict, total=False):
    status: Literal["passed", "failed", "unknown"]
    error_codes: list[str]
    checks: list[CheckEntry]


class FrameStats(TypedDict):
    frame: str
    width: int
    height: int
    black_ratio: float
    white_ratio: float
    mean_brightness: float
    top_border_px: int
    bottom_border_px: int
    left_border_px: int
    right_border_px: int
    content_bbox_ratio: float


class ImageMetrics(TypedDict, total=False):
    sampled_frame_count: int
    short_side: int | None
    aspect_ratio: float | None
    target_aspect_ratio: str
    bits_per_pixel_per_frame: float | None
    compression_risk: str
    black_frame_count: int
    black_frame_ratio: float
    flash_frame_count: int
    overexposed_frame_ratio: float
    median_black_border_ratio: float
    letterbox_or_pillarbox_risk: str
    median_top_border_px: int
    median_bottom_border_px: int
    median_left_border_px: int
    median_right_border_px: int
    median_content_bbox_ratio: float
    frame_stats: list[FrameStats]


class VolumeDetectStats(TypedDict):
    mean_volume_db: float | None
    max_volume_db: float | None


class Ebur128Stats(TypedDict):
    integrated_lufs: float | None
    loudness_range_lu: float | None
    true_peak_dbtp: float | None


class SilenceSpan(TypedDict):
    start: float
    end: float
    duration: float


class EnergySegment(TypedDict):
    start: float
    end: float
    rms_db: float


class BgmStructure(TypedDict, total=False):
    estimated_bpm: int | None
    bpm_confidence: str
    energy_curve: list[EnergySegment]
    high_energy_segments: list[EnergySegment]
    suggested_cut_points: list[float]


class AudioMetrics(TypedDict, total=False):
    has_audio: bool
    mean_volume_db: float | None
    max_volume_db: float | None
    integrated_lufs: float | None
    loudness_range_lu: float | None
    true_peak_dbtp: float | None
    silence_segments: list[SilenceSpan]
    silence_ratio: float | None
    estimated_bpm: int | None
    bpm_confidence: str
    bgm_structure: BgmStructure


class TimelineEvent(TypedDict, total=False):
    id: str
    time: float
    type: str
    strength: float
    confidence: float
    source: str
    notes: str


class AudioEventMeta(TypedDict, total=False):
    estimated_bpm: float | None
    bpm_confidence: str
    method: str
    energy_peak_count: int
    onset_peak_count: int


class VisualEventMeta(TypedDict, total=False):
    method: str
    motion_frame_count: int
    camera_motion_compensation: str
    split_screen_roi_proxy: str
    scene_cut_count: int
    global_motion_peak_count: int
    step_motion_peak_proxy_count: int
    pose_keyframe_count: int
    text_overlay_change_count: int


class AlignedEventMatch(TypedDict, total=False):
    visual_event_id: str
    audio_event_id: str
    visual_time: float
    audio_time: float
    delta_sec: float
    abs_delta_sec: float
    tolerance_sec: float
    alignment_score: float
    visual_type: str
    audio_type: str
    visual_strength: float | None
    audio_strength: float | None


class RhythmPenalty(TypedDict):
    type: str
    value: float
    reason: str


class RhythmDiagnostics(TypedDict, total=False):
    detected_audio_events: int
    detected_visual_events: int
    matched_events: int
    detected_step_events: int
    matched_step_events: int
    detected_scene_cuts: int
    matched_scene_cuts: int
    detected_motion_events: int
    median_delta_sec: float | None
    mad_delta_sec: float | None
    fixability: str
    profile_used: str
    profile_weights: Mapping[str, float]
    penalties: list[RhythmPenalty]


class RhythmScores(TypedDict, total=False):
    final_score: float
    step_sync: float
    cut_sync: float
    motion_sync: float
    pose_keyframe_sync: float
    intro_effect: float
    text_overlay_sync: float
    beat_coverage: float
    phase_consistency: float
    fixability_score: float
    periodicity_score: float
    weighted_sync: float
    structural_match: float
    action_node_sync: float
    global_motion_rhythm: float
    subject_presence: float
    stability: float
    action_burst_sync: float
    speed_change_sync: float
    impact_sync: float
    semantic_pause_sync: float
    expression_change: float
    intro_hook: float


class RhythmEditSuggestion(TypedDict, total=False):
    time: float
    action: str
    target_time: float | None
    delta_sec: float | None
    reason: str
    confidence: str | None


class TimingEditNode(TypedDict, total=False):
    visual_event_id: str | None
    audio_event_id: str | None
    visual_time: float
    target_time: float
    delta_sec: float
    visual_type: str | None
    audio_type: str | None
    node_score: float
    order: int
    suggested_operation: str


class RhythmReviewPoint(TypedDict):
    time: float
    type: str
    severity: str
    reason: str


class BriefFitResult(TypedDict, total=False):
    current_brief_fit: str
    brief_fit_method: str
    brief_fit_confidence: str
    content_confidence: str
    human_decision_required: bool
    notes: list[str]


class ScoreDimensionDetail(TypedDict, total=False):
    score: int | float | None
    format: str
    aspect_ratio: float
    target_platforms: list[str]
    early_event_count: int
    step_score: int | None
    scene_score: int | None
    estimated_bpm: float | int | None
    tags: list[str]
    confidence: str
    status: Literal["needs_visual_semantic_review", "automated_vlm_review", "automated"]
    method: str
    expected_checks: list[str]
    notes: list[str]


class CreativeReview(TypedDict, total=False):
    score: float | None
    score_before_vlm: float | None
    confidence: str
    algorithm_version: str
    weights_version: str
    weights: Mapping[str, float]
    narrative_tags: list[str]
    dimensions: Mapping[str, ScoreDimensionDetail]
    status: Literal["complete", "partial"]
    human_review_required: bool
    available_weight_ratio: float
    missing_dimensions: list[str]
    coverage_note: str
    semantic_gap: str
    vlm_semantic_review: JsonObject


class VersionReview(TypedDict, total=False):
    version_name: str
    path: str
    task_status: Literal["success"]
    technical_status: Literal["pass", "warning", "fail"]
    deterministic_checks: OutputCheckReport
    probe: FFprobeResult
    video_metrics: ImageMetrics
    audio_metrics: AudioMetrics
    creative_review: CreativeReview
    risk_flags: list[str]
    artifacts: Mapping[str, str]


class CompactVersionContext(TypedDict):
    image_index: int
    version_name: str | None
    duration_sec: float | None
    resolution: str
    technical_status: Literal["pass", "warning", "fail", "unknown"] | None
    risk_flags: list[str]
    rule_score: float | None
    rule_dimensions: Mapping[str, int | float | None]
    narrative_tags: list[str]


class VlmSemanticReview(TypedDict, total=False):
    schema_version: str
    status: Literal["unavailable", "failed", "success"]
    preferred_version: str
    confidence: str
    versions: list[JsonObject]
    global_notes: list[str]
    error: str


class RecommendationResult(TypedDict):
    recommendation: Literal["reject", "recut", "small_fix", "publish"] | str
    publish_as_final: bool
    human_decision_required: bool


class RhythmSyncVersionReport(TypedDict, total=False):
    version_name: str
    path: str
    profile: str
    scores: RhythmScores
    diagnostics: RhythmDiagnostics
    review_points: list[RhythmReviewPoint]
    edit_suggestions: list[RhythmEditSuggestion]
    edit_path: list[TimingEditNode]
    audio_meta: AudioEventMeta
    visual_meta: VisualEventMeta
    artifacts: JsonObject


class RhythmSyncComparisonReport(TypedDict, total=False):
    schema_version: str
    profile: str
    requested_profile: str
    preferred_version: str
    human_decision_required: bool
    method: Mapping[str, str]
    versions: list[RhythmSyncVersionReport]
    ranked_versions: list[JsonObject]
    limitations: list[str]


class OutputReviewMetrics(TypedDict, total=False):
    schema_version: str
    task_id: str
    project_id: str
    idea_id: str
    generated_at: str
    dependencies: DependencyStatus
    brief_fit: BriefFitResult
    versions: list[VersionReview]
    rhythm_sync: RhythmSyncComparisonReport
    vlm_semantic_review: VlmSemanticReview


class OutputReviewResult(TypedDict, total=False):
    schema_version: str
    task_id: str
    project_id: str
    idea_id: str
    task_status: Literal["success", "partial", "blocked"]
    technical_status: Literal["pass", "warning", "fail", "unknown"]
    preferred_version: str
    recommendation: str
    publish_as_final: bool
    human_decision_required: bool
    current_brief_fit: str
    summary: str
    metrics: OutputReviewMetrics
    result: JsonObject
