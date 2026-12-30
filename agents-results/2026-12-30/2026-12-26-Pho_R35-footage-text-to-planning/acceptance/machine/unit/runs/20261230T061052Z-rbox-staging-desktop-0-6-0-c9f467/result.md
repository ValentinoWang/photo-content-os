# Acceptance Run: 20261230T061052Z-rbox-staging-desktop-0-6-0-c9f467

- Run ID: 20261230T061052Z-rbox-staging-desktop-0-6-0-c9f467
- Task ID: 2026-12-26-Pho_R35-footage-text-to-planning
- Lane: machine/unit
- Status: PASS
- Acceptance contract: agents-results/2026-12-30/2026-12-26-Pho_R35-footage-text-to-planning/acceptance-contract.md
- Contract version: 1
- Contract SHA-256: 7431fc365e17325258d61916a6e888ceb37da4142f7d64be2d87d59f8a7631cc
- Source identity: 22841c93aab3614c4535d6363ce977b836c88e16
- Runtime identity: rbox
- Executor or reviewer: 执行方（rbox 实跑与预发布站结果引录）
- Started at: 2026-12-30T06:10:52.836002Z
- Completed at: 2026-12-30T06:11:15.000000Z
- Evidence directory: evidence/

## Scope

验证基准 `22841c93aab3614c4535d6363ce977b836c88e16`（Git tree `abe53367bb9a4b51841ff09b5ee998bcbc7c9cc9`，在 `edae830be70273f7f29adfe679566cd98359980e` 之上仅向 `scripts/repository-safety-media-allowlist.json` 新增 3 张验收卡参考图条目，无业务代码或测试改动）。包含 `edae830b` 修复后的开发机 4 份测试实跑结果、`extreme-ratchet` findings=0 结果，以及引录自 `1c9cb0bd` 的预发布站真实电脑端 0.6.0 实跑与其余 9 份开发机测试结论。

## Procedure

1. `edae830b` 修复 `scripts/intake/trip_text_jobs.py` `jobs_status` 静默吞错（REL-21），在开发机（rbox）单进程实跑 4 份测试文件：`tests/test_trip_text_jobs.py`（22 passed）、`tests/test_trip_text_history.py`（5 passed）、`tests/test_trip_text_defaults.py`（22 passed）、`tests/test_library_text_page_ui.py`（5 passed）。
2. 引录 `1c9cb0bd` 的 12-30 预发布站真实电脑端 0.6.0 实跑结论（示例素材）：配对、点允许、自动传一趟 2.5 秒（2 条视频 4 行字 3 张小图，提到孩子的那一行没传，以前的那趟没动）；补传以前的那趟成功；撤回后策划台列表显示已撤回，后台再跑一轮没有重传；手动再传成功，次数变成第 2 版。
3. 引录 `1c9cb0bd` 其余开发机测试全过结论：`desk_connect` 3、`planning_desk_port` 82、`trip_text_send` 8、`trip_text_delivery` 17、`trip_text` 6、`import_direction` 3、`desktop_openapi_route_sync` 4；装上真的 0.6.0 包跑 `p1a_installed_watch` 77、`p1a_studio_project_pick` 18。
4. 运行 `extreme_harness.py check-diff --mode enforce --project-root . --range origin/dev..HEAD` 得 `findings=0`，并核对 `check_repository_safety.py --base origin/dev`。

详细汇总见 `evidence/summary.md`。

## Requirement disposition

| Requirement | Result | Evidence | Notes |
| --- | --- | --- | --- |
| AC-01 | PASS | evidence/summary.md | `edae830b` 开发机 4 份重跑全过、`extreme-ratchet` findings=0，`1c9cb0bd` 预发布站 0.6.0 实跑与其余 9 份测试全过；`22841c93` 仅登记 3 张参考图，安全检查通过。 |
| AC-02 | NOT RUN | 人工验收 H-01 | 等产品负责人确认。 |
| AC-03 | NOT RUN | 人工验收 H-02 | 等产品负责人确认。 |
| AC-04 | NOT RUN | 人工验收 H-03 | 等产品负责人确认。 |
| H-01 | NOT RUN | 人工验收 H-01 | 等产品负责人确认。 |
| H-02 | NOT RUN | 人工验收 H-02 | 等产品负责人确认。 |
| H-03 | NOT RUN | 人工验收 H-03 | 等产品负责人确认。 |

## Findings

None

## Evidence manifest

| Artifact | SHA-256 | Meaning |
| --- | --- | --- |
| evidence/summary.md | e1537f480bb959db4085af88126284f87f772b618a4566f8051d988af0af5d22 | `edae830b` 开发机 4 份重跑与 `extreme-ratchet` 结果、`1c9cb0bd` 预发布站与其余 9 份测试引录及未影响说明 |

## Unverified items

H-01、H-02、H-03 尚待产品负责人在真实环境操作确认；其余 9 份测试与预发布站实跑引录自 `1c9cb0bd`，未在 `edae830b` 重跑。

## Conclusion

AC-01 成立：`edae830b` 修复静默吞错后开发机 4 份相关测试全过且 `extreme-ratchet` findings=0，`1c9cb0bd` 预发布站真实电脑端 0.6.0 实跑与其余 9 份测试全过，`22841c93` 仅登记 3 张参考图。人工验收项 H-01、H-02、H-03 保持待产品负责人确认，不代签通过。
