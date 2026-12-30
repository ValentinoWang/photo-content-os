# 预发布站实跑与开发机测试结果汇总

- 当前验证基准提交：`22841c93aab3614c4535d6363ce977b836c88e16`（Git tree `abe53367bb9a4b51841ff09b5ee998bcbc7c9cc9`）
- 对比基线：`958486f2164e8b0dc0438770a7ad330fa84b9b04`（当前 `origin/dev`）
- 与实跑提交的关系：`22841c93` 在 `edae830be70273f7f29adfe679566cd98359980e`（Git tree `dd36e4ed6d7fe22834393ec37a5eeff5c11625cc`）之上仅向 `scripts/repository-safety-media-allowlist.json` 新增 3 张验收卡参考图条目，无业务代码、接口或测试差异。

## 本次修复与开发机实跑（`edae830b`）

- 修复 `scripts/intake/trip_text_jobs.py` `jobs_status` 的 `except Exception: pass`（REL-21）：改为只捕获 `(trip_text_defaults._CacheCorruptedError, OSError, ValueError, KeyError, TypeError)`，记一条不含路径与账号的警告日志，设 `autoSendSource="unreadable"` 且不再回退 `boundary.lastAutoSend` 冒充 `cached` 或已关闭；在 `tests/test_trip_text_jobs.py` 新增 `test_jobs_status_corrupted_defaults_cache_logs_and_reports_unreadable`。
- 开发机（rbox）单进程实跑 4 份测试文件全部通过：
  - `tests/test_trip_text_jobs.py`：22 passed (20.76s)
  - `tests/test_trip_text_history.py`：5 passed (4.88s)
  - `tests/test_trip_text_defaults.py`：22 passed (6.44s)
  - `tests/test_library_text_page_ui.py`：5 passed (75.21s)

## 真实电脑端 0.6.0 对预发布站实跑与其余开发机测试（引录 `1c9cb0bd`）

- 配对、点允许、自动传一趟 2.5 秒：2 条视频、4 行字、3 张小图，提到孩子的那一行没传，以前的那趟没动。
- 补传以前的那趟成功；撤回后策划台列表显示已撤回，后台再跑一轮没有重传；手动再传成功，次数变为第 2 版。
- 其余开发机测试通过：`desk_connect` 3、`planning_desk_port` 82、`trip_text_send` 8、`trip_text_delivery` 17、`trip_text` 6、`import_direction` 3、`desktop_openapi_route_sync` 4，装上真的 0.6.0 包：`p1a_installed_watch` 77、`p1a_studio_project_pick` 18。

## 未影响说明（供 `Pho_R37` 复核）

- 本批改动范围覆盖 `acceptance.artifacts`、`photo.documentation`、`photo.tests-scripts`、`studio.backend`、`studio.frontend`；未改动电脑端 0.4.1 版本白名单或策划台交视频件到制作台的流程。
- 已以真实电脑端 0.6.0 包通过 `p1a_installed_watch`（77 条）和 `p1a_studio_project_pick`（18 条）。

## 门禁检查

- `extreme_harness.py check-diff --mode enforce --project-root . --range origin/dev..HEAD`：`findings=0`（exit 0）。
- `check_repository_safety.py --base origin/dev` 在提交后复核通过。
