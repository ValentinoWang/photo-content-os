# Acceptance Run: 20261230T100242Z-rbox-663979

- Run ID: 20261230T100242Z-rbox-663979
- Task ID: 2026-12-26-Pho_R35-footage-text-to-planning
- Lane: machine/unit
- Status: PASS
- Acceptance contract: agents-results/2026-12-30/2026-12-26-Pho_R35-footage-text-to-planning/acceptance-contract.md
- Contract version: 1
- Contract SHA-256: 7431fc365e17325258d61916a6e888ceb37da4142f7d64be2d87d59f8a7631cc
- Source identity: 009770c45a76c4f7f2188eb2e0bdddde701f6e42
- Runtime identity: rbox
- Executor or reviewer: 执行方（重绑验收卡，引录开发机测试结论）
- Started at: 2026-12-30T10:02:42.286658Z
- Completed at: 2026-12-30T10:03:02.000000Z
- Evidence directory: evidence/

## Scope

重新绑定未签交付验收卡到 `009770c45a76c4f7f2188eb2e0bdddde701f6e42`（Git tree `fc92822946a7048c855a504a00dc64d460f1f1fa`，基线 `origin/dev` `e7db07b0d2326763d7153937bb9704ec7776fbcc`），涵盖提交 `248a3436`（分镜样例和导出票据替身跟上正式字段，归 `Pho_R34`）与 `009770c4`（「照样传」改字重新拦下与状态图标键改名，归 `Pho_R35`）。

## Procedure

1. 引录开发机（退出码 0）11 个相关测试文件结果共 91 条通过：`export_ticket`、`script_flow`、`studio_approval_pages`、`trip_text_selection`、`trip_text`、`trip_text_jobs`、`trip_text_delivery`、`trip_text_send`、`library_text_page_ui`、`script_page_ui`、`script_frame_ui`。
2. 引录 `e7db07b0` 全量测试结果：4401 条通过、4 条失败，这 4 条即由 `248a3436` 与 `009770c4` 两笔修掉，修后单跑 4 条通过。
3. 保留原卡 `20261230T061052Z-rbox-staging-desktop-0-6-0-c9f467`（基于 `22841c93`）中的开发机 4 份重跑、真 0.6.0 包与 12-30 预发布站实跑证据供追溯。

详细汇总见 `evidence/summary.md`。

## Requirement disposition

| Requirement | Result | Evidence | Notes |
| --- | --- | --- | --- |
| AC-01 | PASS | evidence/summary.md | 开发机 11 个相关测试文件 91 条通过；`e7db07b0` 全量 4401 过 4 红，两笔修掉后单跑 4 过。 |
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
| evidence/summary.md | ac4dbe5bcbecd1c3685c8029aa8f10decf3d06d04af126ee3a617d099ea18331 | 绑定 `009770c4` 的开发机 11 文件 91 过及 4 条修复验证汇总 |

## Unverified items

H-01、H-02、H-03 尚待产品负责人在真实环境操作确认；本 run 为重绑验收卡时引录的开发机测试结果，未在本次任务内重跑全量测试。

## Conclusion

AC-01 成立：`009770c4` 绑定范围内开发机 11 个相关测试文件 91 条通过，`e7db07b0` 全量 4 红由 `248a3436` 与 `009770c4` 修复且修后单跑 4 过。人工验收项 H-01、H-02、H-03 保持待产品负责人确认，不代签通过。
