# Acceptance Run: 20261230T090131Z-rbox-a0728d

- Run ID: 20261230T090131Z-rbox-a0728d
- Task ID: 2026-12-30-Pho_R34-web-shots-to-rough-cut-desk
- Lane: machine/unit
- Status: PASS
- Acceptance contract: agents-results/2026-12-30/2026-12-30-Pho_R34-web-shots-to-rough-cut-desk/acceptance-contract.md
- Contract version: 1
- Contract SHA-256: fcff288af6e20e78bda33c6ed26229710f46631460899ec76c5488a1ad3fb26d
- Source identity: 9c753887f556df407f584dab29b8de569ef4cafc
- Runtime identity: rbox
- Executor or reviewer: 执行方（开发机测试与预发布实跑汇总）
- Started at: 2026-12-30T09:01:31.783979Z
- Completed at: 2026-12-30T09:01:49.000000Z
- Evidence directory: evidence/

## Scope

验证基准 `9c753887f556df407f584dab29b8de569ef4cafc`（Git tree `b9f7b47409aa66046bce2eb04a00be71c47ef332`，在 `6d9cabc6556c1e7175b1aa51532d5198a255be05` 与代码定稿 `1ea14e0706b259a5e98ec33d0186cc92a503cb9e` 之上仅向 `scripts/repository-safety-media-allowlist.json` 新增 4 张验收卡参考图条目，无业务代码、接口或测试差异）。汇总开发机单进程 32 份相关测试、真实 0.6.0 安装包 3 份测试及 12-30 预发布站示例素材真机走查结论。

## Procedure

1. 引录本分支定稿在开发机（rbox）单进程实跑的 32 份相关测试结果（含 `board_arrange` 23、`storyboard_table` 43、`cut_plan_api` 17、`cut_page_ui` 4、`board_page_ui` 7、`refine_session` 32、`r226_api` 31、`r226_drafts` 20、`r226_jobs` 57、`planning_desk_port` 88、`trip_text_jobs` 22 等全部通过）。
2. 引录装真实电脑端 0.6.0 包实跑 3 份测试全过：`p1a_studio_project_pick` 18、`p1a_installed_watch` 78、`first_cut_gate` 12。
3. 引录 12-30 示例素材对预发布站真机走查结果：网页选 3 镜、交给电脑、领单、按分镜摆好、渲染预览 19.5 秒和切点吻合；电脑改第 2、3 镜写回，网页显示新的，第 1 镜没动；两边都改时列出两种选法；三种缺片各写各的原因；重复领单和重复写回不出第二份。
4. 核对 `scripts/repository-safety-media-allowlist.json` 登记的 4 张合成示例画面参考图摘要一致，并在提交后复核 `check_repository_safety.py --base origin/dev` 与 `harnessctl.py acceptance check-delivery --project . --range origin/dev..HEAD`。

详细汇总见 `evidence/summary.md`。

## Requirement disposition

| Requirement | Result | Evidence | Notes |
| --- | --- | --- | --- |
| AC-01 | PASS | evidence/summary.md | 开发机 32 份相关测试、真 0.6.0 包 3 份测试与 12-30 预发布站示例素材走查全过；`9c753887` 仅登记 4 张参考图。 |
| AC-02 | NOT RUN | 人工验收 H-01 | 等产品负责人确认。 |
| AC-03 | NOT RUN | 人工验收 H-02 | 等产品负责人确认。 |
| AC-04 | NOT RUN | 人工验收 H-03 | 等产品负责人确认。 |
| AC-05 | NOT RUN | 人工验收 H-04 | 等产品负责人确认。 |
| H-01 | NOT RUN | 人工验收 H-01 | 等产品负责人确认。 |
| H-02 | NOT RUN | 人工验收 H-02 | 等产品负责人确认。 |
| H-03 | NOT RUN | 人工验收 H-03 | 等产品负责人确认。 |
| H-04 | NOT RUN | 人工验收 H-04 | 等产品负责人确认。 |

## Findings

None

## Evidence manifest

| Artifact | SHA-256 | Meaning |
| --- | --- | --- |
| evidence/summary.md | d6e69c4e2442dbc7cb4ca553e55844f0162d81124e32ac9123ffe137c071c012 | 开发机 32 份测试、真 0.6.0 包 3 份测试、12-30 预发布站走查与重叠卡说明 |

## Unverified items

H-01、H-02、H-03、H-04 尚待产品负责人在真实环境操作确认；开发机测试与预发布站实跑为本分支定稿验证引录，本次提交仅补验收材料与 4 张参考图放行登记，未重跑全部 32 份测试。

## Conclusion

AC-01 成立：开发机 32 份相关测试、真实 0.6.0 安装包 3 份测试与 12-30 预发布站示例素材走查全过，`9c753887` 仅登记 4 张参考图且无业务代码差异。人工验收项 H-01、H-02、H-03、H-04 保持待产品负责人确认，不代签通过。
