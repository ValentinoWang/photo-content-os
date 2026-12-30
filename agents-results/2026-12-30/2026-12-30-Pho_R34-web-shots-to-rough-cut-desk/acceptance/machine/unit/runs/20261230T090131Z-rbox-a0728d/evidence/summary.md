# 开发机测试、真包测试与预发布站实跑结果汇总

- 当前验证基准提交：`9c753887f556df407f584dab29b8de569ef4cafc`（Git tree `b9f7b47409aa66046bce2eb04a00be71c47ef332`）
- 对比基线：`2c5c909288128f5586762bfdcedaebd655f4ccb5`（当前 `origin/dev`）
- 与代码定稿提交的关系：`9c753887` 在 `6d9cabc6556c1e7175b1aa51532d5198a255be05`（仅登记需求卡与两页设计规格）及代码提交 `1ea14e0706b259a5e98ec33d0186cc92a503cb9e` 之上，仅向 `scripts/repository-safety-media-allowlist.json` 新增 4 张验收卡参考图条目，无业务代码、接口或测试差异。

## 开发机单进程相关测试汇总（引录自本分支定稿验证）

- 32 份相关测试在开发机单进程全部通过，关键文件结果：
  - `tests/test_board_arrange.py`：23 passed
  - `tests/test_storyboard_table.py`：43 passed
  - `tests/test_cut_plan_api.py`：17 passed
  - `tests/test_cut_page_ui.py`：4 passed
  - `tests/test_board_page_ui.py`：7 passed
  - `tests/test_refine_session.py`：32 passed
  - `tests/test_r226_api.py`：31 passed
  - `tests/test_r226_drafts.py`：20 passed
  - `tests/test_r226_jobs.py`：57 passed
  - `tests/test_planning_desk_port.py`：88 passed
  - `tests/test_trip_text_jobs.py`：22 passed
  - 其余同批相关测试均通过（含 `test_desk_tools_report` 8 passed、`test_edit_handoff_pack` 7 passed 等）。
- 装真实电脑端 0.6.0 包跑 3 份真包测试全过：
  - `tests/test_p1a_studio_project_pick.py`：18 passed
  - `tests/test_p1a_installed_watch.py`：78 passed
  - `tests/test_first_cut_gate.py`：12 passed

## 12-30 预发布站示例素材真机走查结果（引录自本分支走查）

- 网页选 3 镜、交给电脑、领单、按分镜顺序摆好，渲染预览 `preview.mp4` 实测 19.5 秒，3 镜切点（0..3000 / 3000..6000 / 6000..8500 ms）与 3 缺镜保时长（11000 ms）完全吻合。
- 电脑改第 2、3 镜写回后网页显示新的选段和起止，第 1 镜没动；写回后已落盘 `confirmedAsset` 并移除 `stale_handoff`，重开或重排保持 `synced`。
- 网页和电脑同时改同一镜时，列出两边各自的选法，由人选择后才继续，没有自动覆盖。
- 三种缺片（原片不在这台电脑 `missing`、选的这段超出片长 `out_of_range`、这段素材已撤回 `withdrawn`）各写各的原因与处理方式，不被分镜备注或「还没对上」覆盖，其余镜头照常摆好。
- 重复领单和重复写回保持幂等，不产生第二份项目、运行记录或绑定。
- 电脑端默认启动自动探测 ffmpeg/ffprobe 上报 `video_tools`（launchd 最小 PATH 下补齐 Homebrew 目录）。

## 与已有卡重叠说明

- `2026-12-28-Pho_R37-accept-desktop-041`（已通过）：声明 `unaffected`。本批改动未改变电脑端 0.4.1 版本白名单或配对接收流程；装真 0.6.0 包跑 `p1a_installed_watch`（78 条）、`p1a_studio_project_pick`（18 条）、`first_cut_gate`（12 条）全过。
- `2026-12-26-Pho_R35-footage-text-to-planning`（待验收，未通过）：按门禁规则声明 `independent`（未通过条目不能声明 `unaffected`）。R35 负责新视频自动传文字和小图、补传旧素材与撤回；R34 负责把网页选好的镜头接进电脑端粗剪并写回改动，`trip_text_jobs` 22 条通过。
- `2026-12-29-Pho_R38-accept-desktop-050`、`2026-12-29-Pho_R39-phone-photos`：仓库内尚无已递交验收卡（仅需求卡），均未受影响（R38 为电脑端 0.5.0 版本识别，R39 为手机照片整理与相册）。

## 安全与契约检查

- `scripts/check_repository_safety.py --base origin/dev` 在提交后复核通过。
- 4 张参考图均为合成示例画面，无人像、无私人素材，已登记至 `scripts/repository-safety-media-allowlist.json`。
