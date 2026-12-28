# Machine evidence

- Run ID: wheel-041-04
- Status: PASS
- Source identity: 1fcd54cc284bfad124883385f5236efb88b08d4c
- Layer: machine/unit

## Execution

Recorded at: 2026-12-28T00:47:13.928054+00:00

## Command 1

```
rbox run . -- bash docs/tasks/2026-12-28-wheel-041/verify-with-live-wheel.sh tests/test_p1a_installed_watch.py tests/test_openclaw_video_execution.py tests/test_p1a_studio_project_pick.py tests/test_backend_hotspots_concat_recovery.py tests/test_pf_agent_runtime.py tests/test_pf2_agent_runtime.py
```

Execution target: rbox

Exit code: 0

```
Pseudo-terminal will not be allocated because stdin is not a terminal.
[rbox] sync 耗时 准备=0s 清单(git)=0s 清单(哈希)=0s compare=1s rsync=1s finish=1s Core=0s 总=3s
[rbox] sync(增量)：3036 个文件
[photo] 若缺少 torch、torchvision、open_clip_torch 或 musicdl，请在 rbox 前加 PHOTO_FULL_DEPS=1
[photo] .venv HIT
[photo] 浏览器 HIT 1228 (0s)
[photo] ffmpeg 9.1 HIT
 + anyio==4.16.0
 + dnspython==2.7.0
 + h11==0.16.0
 + httpcore==1.0.9
 + httpx==0.28.1
 + jaraco-classes==3.4.0
 + jaraco-context==6.1.2
 + jaraco-functools==4.6.0
 + jeepney==0.9.0
 + keyring==25.6.0
 + mediapilot==0.4.1 (from file:///tmp/pw.SkCj7j/mediapilot-0.4.1-py3-none-any.whl)
 + more-itertools==11.2.1
 - packaging==26.4
 + packaging==26.2
 + pydantic==2.11.7
 + pydantic-core==2.33.2
 + rfc3986==2.0.0
 + secretstorage==3.5.0
 + typing-inspection==0.4.5
................................................................... [ 53%]
...........................................................    [100%]
=============================== warnings summary ===============================
tests/test_pf_agent_runtime.py::NativeRuntimeTests::test_failed_shot_retry_preserves_other_frames_voice_and_run
tests/test_pf_agent_runtime.py::NativeRuntimeTests::test_native_composition_projection_and_replay
tests/test_pf_agent_runtime.py::NativeRuntimeTests::test_native_kdenlive_projection_uses_explicit_backend
tests/test_pf2_agent_runtime.py::Stage5RuntimeTests::test_revision_only_renders_target_preserves_old_run_and_returns_poster
tests/test_pf2_agent_runtime.py::Stage5RuntimeTests::test_teaching_revision_reuses_other_animation_and_exports_kdenlive
  /Users/vsiyo/.local/share/task-worktrees/production-desk-wheel-041/tests/test_pf_agent_runtime.py:89: DeprecationWarning: jsonschema.RefResolver is deprecated as of v4.18.0, in favor of the https://github.com/python-jsonschema/referencing library, which provides more compliant referencing behavior as well as more flexible APIs for customization. A future release will remove RefResolver. Please file a feature request (on referencing) if you are missing an API for the kind of customization you need.
    validator=jsonschema.Draft202012Validator(doc['components']['schemas']['CreationVideoCandidate'],resolver=jsonschema.RefResolver.from_schema(doc))

tests/test_pf_agent_runtime.py::NativeRuntimeTests::test_failed_shot_retry_preserves_other_frames_voice_and_run
tests/test_pf_agent_runtime.py::NativeRuntimeTests::test_native_composition_projection_and_replay
tests/test_pf_agent_runtime.py::NativeRuntimeTests::test_native_kdenlive_projection_uses_explicit_backend
tests/test_pf2_agent_runtime.py::Stage5RuntimeTests::test_revision_only_renders_target_preserves_old_run_and_returns_poster
tests/test_pf2_agent_runtime.py::Stage5RuntimeTests::test_teaching_revision_reuses_other_animation_and_exports_kdenlive
  /Users/vsiyo/.local/share/task-worktrees/production-desk-wheel-041/tests/test_pf_agent_runtime.py:92: DeprecationWarning: jsonschema.RefResolver is deprecated as of v4.18.0, in favor of the https://github.com/python-jsonschema/referencing library, which provides more compliant referencing behavior as well as more flexible APIs for customization. A future release will remove RefResolver. Please file a feature request (on referencing) if you are missing an API for the kind of customization you need.
    validator=jsonschema.Draft202012Validator(doc['components']['schemas']['CreationVideoShotProgress'],resolver=jsonschema.RefResolver.from_schema(doc))

-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html
126 passed, 10 warnings, 15 subtests passed in 193.12s (0:03:13)
[rbox] 退出码 0，完整日志 /home/ubuntu/.prbox/requests/b973b6984fcd00db5963b124f8f3f306/run-084344-45555-5e1d9a95786e415ebad1d8f6f6fe5998.log
租约仍有任务/状态已变，跳过释放
{
  "status": "busy_or_changed",
  "exit_code": 0
}
```
