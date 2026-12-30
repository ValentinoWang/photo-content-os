# 开发机测试结果汇总（重新绑定到 `009770c4`）

- 验证基准提交：`009770c45a76c4f7f2188eb2e0bdddde701f6e42`（Git tree `fc92822946a7048c855a504a00dc64d460f1f1fa`）
- 对比基线：`e7db07b0d2326763d7153937bb9704ec7776fbcc`（`origin/dev`）
- 涵盖提交：
  - `248a34368e298e68c494e9c7e7af5f0b74d50e7f`（分镜样例和导出票据替身跟上 `selectedSpan`、`metrics` 两个正式字段，归 `2026-12-30-Pho_R34-web-shots-to-rough-cut-desk`）
  - `009770c45a76c4f7f2188eb2e0bdddde701f6e42`（「照样传」的那句改过字就重新拦下，素材文字页状态图标键改名，归 `2026-12-26-Pho_R35-footage-text-to-planning`）

## 开发机验证事实（退出码 0）

- 11 个相关测试文件共 91 条全部通过：`export_ticket`、`script_flow`、`studio_approval_pages`、`trip_text_selection`、`trip_text`、`trip_text_jobs`、`trip_text_delivery`、`trip_text_send`、`library_text_page_ui`、`script_page_ui`、`script_frame_ui`。
- `e7db07b0` 的全量测试结果为 4401 条通过、4 条失败；这 4 条失败即由 `248a3436` 与 `009770c4` 两笔修掉，修后单跑 4 条全部通过。
- 原卡 `20261230T061052Z-rbox-staging-desktop-0-6-0-c9f467`（基于 `22841c93`）记录的开发机 4 份重跑、真 0.6.0 包与 12-30 预发布站实跑结果仍保留在同目录供追溯。

## 范围与未改项说明

- 本次仅重新绑定未签交付验收卡到 `009770c4` 并更新机器证据与 `handoff.json`；未改 `checklist.md`、参考图、`scripts/repository-safety-media-allowlist.json`、`studio/`、`scripts/` 或 `tests/`。
- 人工验收项 `H-01`、`H-02`、`H-03` 保持待产品负责人确认，未代签。
