# Machine evidence

- Run ID: pho-r29-831c33d
- Status: PASS
- Source identity: 831c33d120a1a7c1ecc56037dce5c35e5fb7c6a6
- Layer: machine/unit

## Execution

Recorded at: 2026-12-23T23:36:36.997971+00:00

## Command 1

```
rbox run . -- bash -c 'set -uo pipefail; export PATH="$PHOTO_BIN:$PATH"; D=$(mktemp -d /tmp/pd-ev.XXXX)
part() { n=$1; shift; TMPDIR=$(mktemp -d "$D/t.XXXX") timeout 900 "$@" > "$D/$n.log" 2>&1; c=$?; echo "$n 退出码 $c ：$(tail -1 "$D/$n.log" | cut -c1-160)"; [ $c = 0 ] || { grep -E "^(FAILED|ERROR)" "$D/$n.log" | head -12 | cut -c1-240; echo "$n" >> "$D/bad"; }; }
t() { n=$1; shift; part "$n" .venv/bin/python -m pytest -q -p no:cacheprovider "$@"; }
# These count overlaps within 30 ms or give a job only 5 s, so they run before the disk gets busy.
t 直出派工 tests/test_backend_hotspots_direct_dispatch.py tests/test_r276_direct_video.py tests/test_r278_style_base.py
t 直出其余 tests/test_pho_r05_aesthetic_lint.py tests/test_r276_direct_c.py tests/test_r278_clips.py tests/test_r283_style_library.py tests/test_revision_draft_errors.py tests/test_wave2_direct_studio_atomic.py tests/test_r276_direct_api.py tests/test_r277_api.py --deselect tests/test_r276_direct_api.py::test_promo_recipe_catalog
t 传输 tests/test_backend_hotspots_studio_transport.py tests/test_plan_inbox_batches.py tests/test_r226_api.py &
t 审片 tests/test_backend_hotspots_media_review.py tests/test_studio_review.py tests/test_project_import_order.py &
t 挑镜头 tests/test_backend_hotspots_shot_selection.py tests/test_shot_selection_a2.py &
t 直出渲染 tests/test_backend_hotspots_direct_render.py tests/test_r276_direct_d.py tests/test_video_black_frames.py tests/test_r276_direct_media.py --deselect tests/test_r276_direct_media.py::test_real_html_render_and_poster &
t 改稿 tests/test_r277_revisions.py &
t 粗剪 tests/test_backend_hotspots_roughcut_contract.py tests/test_r226_jobs.py tests/test_r226_planner.py tests/test_concat_backend.py &
t 字幕和续接 tests/test_backend_hotspots_preflight.py tests/test_direct_video_subtitles.py tests/test_backend_hotspots_concat_recovery.py tests/test_pf_video_pipeline.py --deselect tests/test_backend_hotspots_concat_recovery.py::test_installed_restart_with_lost_open_record_blocks_without_rebuild --deselect tests/test_backend_hotspots_concat_recovery.py::test_installed_lease_restart_and_lost_upload_keep_one_candidate_digest --deselect tests/test_pf_video_pipeline.py::PreviewAndBlackFrameTests::test_real_60fps_source_projects_without_a_false_tail_cut &
wait
[ ! -e "$D/bad" ]
'
```

Execution target: rbox

Exit code: 0

```
Pseudo-terminal will not be allocated because stdin is not a terminal.
[rbox] sync 耗时 准备=0s 清单(git)=0s 清单(哈希)=1s compare=4s rsync=0s finish=0s Core=0s 总=5s
[rbox] sync(增量)：2684 个文件
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
[photo] .venv HIT
[photo] ffmpeg 9.1 HIT
[rbox] 排队 heavy：23:32:16 开始等
[rbox] 轮到了，排了 0 秒（槽位 1,2,3,4）
直出派工 退出码 0 ：133 passed in 20.54s
直出其余 退出码 0 ：126 passed, 1 deselected in 46.61s
审片 退出码 0 ：33 passed in 10.21s
挑镜头 退出码 0 ：31 passed in 30.59s
直出渲染 退出码 0 ：31 passed, 1 deselected, 9 subtests passed in 40.84s
字幕和续接 退出码 0 ：47 passed, 7 skipped, 3 deselected, 6 subtests passed in 46.91s
传输 退出码 0 ：59 passed in 71.05s (0:01:11)
粗剪 退出码 0 ：170 passed in 102.37s (0:01:42)
改稿 退出码 0 ：54 passed in 103.70s (0:01:43)
[rbox] 退出码 0，完整日志 /root/.rbox/run-072942-42131-003e1f3444c34f9da8a29fe0966ab0d7.log
{"schema": "rbox-task/v1", "request_id": "rbox-1b00b8a8a29a485cba6a1902ae18d6a3", "lease_id": "lease-b970c9c35c4e43dbb65e15ec703c0335", "generation": 1, "task_id": "run-072942-42131-003e1f3444c34f9da8a29fe0966ab0d7", "host": "hed-b970c9c35c4e-g1", "log": "/root/.rbox/run-072942-42131-003e1f3444c34f9da8a29fe0966ab0d7.log", "exit_code": 0}
{
  "status": "released",
  "exit_code": 0
}
```
