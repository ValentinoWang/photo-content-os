<!-- drive-task-kind: unit -->

## 背景

按 [03-收敛稿](/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/03-收敛稿.md) 和探针行号执行，起点 `f0209ef`。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| U09 | `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/avatar/videoretalk.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/music_analysis/approved_frontend_copy.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/music_analysis/build_frontend_fixtures.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/music_analysis/verify_runtime.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/music_library/platforms.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/music_library/sources/client_files.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/qa/capture_nfd_gallery.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/qa/compare_r220_screenshots.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/qa/measure_r227_real_audio.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/qa/r275_browser_fixture.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/qa/r275_screenshot_bundle.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/qa/verify_r227_real_audio.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/tooling/create_demo_project.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/tooling/export_studio_openapi.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/tooling/setup_edit_tools.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/tooling/sync_obsidian_docs.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/tooling/validate_review_capability_registry.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/video_render/compose.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/video_tools/video_black_frames.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/video_tools/video_derivatives.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/video_tools/video_subtitles.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests/test_wave2_tool_atomic_writes.py`（新建） | 本单元命中清单 | 修复报告、安装标记与二进制下载，保留工具输入和产出格式 | `/bin/bash -c 'unit_root=$(/usr/bin/git rev-parse --show-toplevel) && /Users/vsiyo/.local/share/task-scratch/xr24-wave2/w2t2/bin/rtest.sh "$unit_root" photo "$unit_root/tests/"{test_wave2_tool_atomic_writes.py,test_atomic_report_writers.py,test_capture_nfd_gallery.py,test_demo_trial.py,test_edit_tools_runtime.py,test_review_capability_registry.py,test_douyin_music_api.py,test_music_library.py,test_music_egress.py,test_avatar_videoretalk.py,test_avatar_http_oss.py,test_video_render.py,test_video_black_frames.py,test_pf2_derivatives.py,test_direct_video_subtitles.py,test_r223_music_analysis_runtime.py} -q && probe=$(/Users/vsiyo/.local/share/task-scratch/xr24-wave2/w2t2/bin/rprobe.sh "$unit_root" /tmp/photo-extreme-ratchet-wave2-U09.json scripts/avatar/videoretalk.py scripts/music_analysis/approved_frontend_copy.py scripts/music_analysis/build_frontend_fixtures.py scripts/music_analysis/verify_runtime.py scripts/music_library/platforms.py scripts/music_library/sources/client_files.py scripts/qa/capture_nfd_gallery.py scripts/qa/compare_r220_screenshots.py scripts/qa/measure_r227_real_audio.py scripts/qa/r275_browser_fixture.py scripts/qa/r275_screenshot_bundle.py scripts/qa/verify_r227_real_audio.py scripts/tooling/create_demo_project.py scripts/tooling/export_studio_openapi.py scripts/tooling/setup_edit_tools.py scripts/tooling/sync_obsidian_docs.py scripts/tooling/validate_review_capability_registry.py scripts/video_render/compose.py scripts/video_tools/video_black_frames.py scripts/video_tools/video_derivatives.py scripts/video_tools/video_subtitles.py tests/test_wave2_tool_atomic_writes.py) && printf "%s\n" "$probe" && /usr/bin/grep -Fxq "范围内命中 0" <<< "$probe"'` | 报告覆盖路径、marker 语义、下载和二进制输出验证完整，失败保留旧结果，27 处命中归零。 |

- 目标层：small / medium

## 命中清单

27 处。下列路径与单元表中的绝对路径对应，编号后是起点行号。

- `scripts/avatar/videoretalk.py` · `REL-23` `304`
- `scripts/music_analysis/approved_frontend_copy.py` · `REL-23` `22`
- `scripts/music_analysis/build_frontend_fixtures.py` · `REL-23` `48`
- `scripts/music_analysis/verify_runtime.py` · `REL-23` `104`
- `scripts/music_library/platforms.py` · `REL-23` `164`、`180`
- `scripts/music_library/sources/client_files.py` · `REL-23` `93`
- `scripts/qa/capture_nfd_gallery.py` · `REL-23` `761`、`856`
- `scripts/qa/compare_r220_screenshots.py` · `REL-23` `76`
- `scripts/qa/measure_r227_real_audio.py` · `REL-23` `117`
- `scripts/qa/r275_browser_fixture.py` · `REL-23` `31`、`86`
- `scripts/qa/r275_screenshot_bundle.py` · `REL-23` `84`
- `scripts/qa/verify_r227_real_audio.py` · `REL-23` `33`、`37`、`115`
- `scripts/tooling/create_demo_project.py` · `REL-23` `58`
- `scripts/tooling/export_studio_openapi.py` · `REL-23` `41`
- `scripts/tooling/setup_edit_tools.py` · `REL-23` `143`、`154`
- `scripts/tooling/sync_obsidian_docs.py` · `REL-23` `32`
- `scripts/tooling/validate_review_capability_registry.py` · `REL-23` `353`
- `scripts/video_render/compose.py` · `REL-23` `136`
- `scripts/video_tools/video_black_frames.py` · `REL-23` `43`
- `scripts/video_tools/video_derivatives.py` · `REL-23` `132`
- `scripts/video_tools/video_subtitles.py` · `REL-23` `221`

## 实施要求

- 迁移 driver、报告、PNG、vault 文档和 OpenAPI 导出，复用已有链接/权限回归。
- 保留 .segments、NCM 分块、校验和清理；所有工具产物沿用路径与权限。
- 保留 QA 失败日志和安装标记。缺直接覆盖的工具用临时目录和子进程替身。

## 直接相关测试

目录为 `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests`。单元表的命令把以下文件展开为子工作区对应的绝对路径。

- 可写 `test_wave2_tool_atomic_writes.py`
- 只读 `test_atomic_report_writers.py`、`test_capture_nfd_gallery.py`、`test_demo_trial.py`、`test_edit_tools_runtime.py`、`test_review_capability_registry.py`、`test_douyin_music_api.py`、`test_music_library.py`、`test_music_egress.py`、`test_avatar_videoretalk.py`、`test_avatar_http_oss.py`、`test_video_render.py`、`test_video_black_frames.py`、`test_pf2_derivatives.py`、`test_direct_video_subtitles.py`、`test_r223_music_analysis_runtime.py`

## 验收标准与完成条件

- 报告覆盖路径、marker 语义、下载和二进制输出验证完整，失败保留旧结果，27 处命中归零。
- 前台执行表中命令，测试通过且范围命中 0。起点已有失败须附同环境及相同选择器的 f0209ef 复现和范围探针。
- 文件只改上表，使用合成夹具，不调付费接口、不跑本机测试、不 push。验证后只在子工作区提交一笔，交提交号、真实退出码、探针输出和异常取舍。

## 依赖

U02 的共享入口提交已合入本子工作区起点。按 [接口表](/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/units/接口表.md) 选用入口，禁止复制原子写实现。

## 查重记录

- 新增依赖：无
- 新增公共函数：无
记录：/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/units/接口表.md

## 规则卡短表

| 触发场景 | 必须做到 | 会失败的反例 | 检查命令 |
| --- | --- | --- | --- |
| REL-23 流式写入 | 保持分块和出错前的成品，日志仍可检查 | 大文件拼到内存或覆盖原结果 | 单元表 |
| TEST-04 回归数据 | 覆盖实际字段与失败分支，只用夹具 | 只构造一路成功 | 单元表 |

## 固定规则

- 工作区主人是派你的会话 c3e72002-1207-4e55-9a02-7f4b2d8e2202，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。
