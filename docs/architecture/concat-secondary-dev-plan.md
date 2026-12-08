# 开源剪辑器 Concat 二次开发与深度集成方案

> 依据：2026-11-23 剪辑路线决策（RefShelf `docs/decisions/2026-11-23-editing-route.md`）、T6 Concat v0.2.12 9 项本机实测（`RefShelf/docs/tasks/T6-concat-trial/REPORT.md`），以及 `production-desk` 当前后端与前端源码实测（2026-11-28）。

## 1. 为什么选 Concat 做开源二次开发底座

对比过去试过的 OpenChatCut、OpenFilm、Kdenlive 和 ChatCut：

| 维度 | Concat（v0.2.12，AGPL-3.0） | Kdenlive（OTIO/XML） | OpenFilm / OpenChatCut | ChatCut（闭源外部） |
| --- | --- | --- | --- | --- |
| 程序建粗稿精度 | Headless MCP（46 个工具），切点 **0 帧误差** | MLT XML 拼接，多轨音频映射易漂移 | 导出卡顿/缺成熟 NLE | 需登录与积分 |
| 透明动效叠层 | **支持**（ProRes 4444 MOV 实测通过） | 支持但轨道配置重 | 未闭环 | 不支持 |
| 中文字幕与标题 | **正常**（需二次开发统一字体与字号） | 需外部字体配置 | 不稳定 | 待验证 |
| 精修后回读时间线 | **`timeline_read` 原生支持** | 需解析 XML | 仅内存状态 | 不支持 |
| 二次开发空间 | Rust 原生应用 + 完整 MCP 协议，可 Fork 定制 | C++/Qt 体量过大 | 网页自研时间线成本按月计 | 不可改源码 |

结论：**放弃从零写网页 NLE，以开源 `jub0t/Concat` 为底座做定向 Fork 二次开发**，并与 `production-desk`（Photo Content OS Studio）形成「Studio 管素材/AI 挑镜头/配乐卡点/直出动效 → Concat 管时间线精修/回读/导出」的双端闭环。

## 2. 现有已打通部分 vs 实测暴露的 5 个核心缺口

### 2.1 已经打通（不重做）
- 后端适配器：[concat_adapter.py](../../scripts/edit_backends/editors/concat_adapter.py) 与 [concat_mcp.py](../../scripts/edit_backends/editors/concat_mcp.py) 已实现 `probe / render / open_for_refine / read_back`，通过 `Pho_R06 / R14 / R18 / R22` 测试。
- 本机试跑资产：Concat v0.2.12（`macos-arm64`，SHA-256 已验）已在 `~/.local/share/concat-trial/app/Concat.app`。
- 前端对齐（本轮已完成）：工作台「本机能力」、设置「剪辑软件」、「按素材剪 vlog」出草稿弹窗、`handoff.js` 开源软件列表均已把 `Concat` 置顶为开源主力。

### 2.2 需要二次开发解决的 5 个真实缺口

1. **P0 · Vlog 多素材粗剪直出 Concat 工程（纯适配层 + 轻量 MCP 补齐）**
   - 现状：`concat_adapter.py` 目前只服务单源口播（整段放轨再 `clips_split` + `clips_remove`），多段 Vlog 镜头（视频+照片+多首配乐+J-Cut 声音提前+现场声铺底+说话压低 Ducking）在 `roughcut_capabilities.py` 仍标为 `multi_source_unverified`。
   - 改造：基于现有 MCP 的 `media_import` + `clips_add_sequence` + `clip_trim` + `track_add` + `keyframe_set`，实现 `compile_roughcut_edl -> Concat 工程` 转换器；如 `keyframe_set` 对音频增益包络不足，在 Fork 里补齐 `audio_gain_keyframe` 工具。
2. **P0 · 中文字幕/标题排印与 SRT 一键导入**
   - 现状（T6 实测）：默认标题字号 `0.09` 在 9:16 竖屏折行被裁；标题衬线、字幕无衬线字体不统一；`media_import` 会把 `.srt` 当成音频素材，只能客户端逐条调用 `captions_add`。
   - 改造：在 Concat Fork 内置思源黑体/苹方中文字体预设、按画幅自动计算安全区字号（竖屏默认 `0.055–0.06`）、新增 `captions_import_srt` 工具与统一样式模板。
3. **P1 · 解除「开窗锁工程」+ 导出自动回传 Studio**
   - 现状（`Pho_R22` 实测）：Concat GUI 打开同一工程时，Studio 调用 `read_back` 会因文件锁报错 `concat_project_in_use`，用户必须手工关窗再把成片拖回 Studio。
   - 改造：
     - MCP 侧新增只读快照模式（`timeline_read --readonly` 或经窗口 IPC 读取当前已保存状态），消除回读锁冲突；
     - Concat 顶栏 `Export` 旁增加「**导出并回传制作台**」按钮：读取工程内 `.studio-return.json`（含本地 `127.0.0.1` Studio 回调地址与 `project_id / revision`），导出完自动 POST 到 Studio 触发播放/音画/帧数/原片四项核验。
4. **P1 · 直出 HTML 动效镜头原位热替换**
   - 现状：制作台直出生成的透明 ProRes 4444 MOV 叠进 Concat 后，改一句文案需重渲并重新对齐入出点。
   - 改造：在 Concat 工程媒体元数据记录 `studio_shot_id`，当 Studio 重新渲染同一 `shot_id` 时，经 MCP `media_relink` 原位替换素材并保持时间线入出点、层级和关键帧不变。
5. **P2 · 中文精简界面与轨道滚动修复**
   - 现状（T6 `gui.png` 实测）：全英文界面、右侧工程属性偏开发者视角、字幕轨在滚区上缘只露半截。
   - 改造：Fork 仓库做简体中文 UI 本地化、默认展开字幕与动效轨并修复上缘裁切、隐藏本项目不用的生成式 AI/贴纸入口，让精修界面聚焦「时间线微调 + 字幕校对 + 一键回传」。

## 3. 分阶段实施路线与门禁

| 阶段 | 目标与交付物 | 预计周期 | 验收标准（可机判 + 实机） |
| --- | --- | --- | --- |
| **Phase 0（不改源码）** | 将本机 Concat 0.2.12 正式装入 `/Applications/Concat.app`；跑通 10 分钟+ 4K 真实长口播压测；在 `production-desk` 实现多源 Vlog EDL → Concat 适配器 | 1–2 天 | 真实长口播 0 帧漂移导出；Vlog 多镜头+音乐+J-Cut 在 Concat 可打开且 `roughcut_capabilities` 解锁 `concat` |
| **Phase 1（Fork 构建与中文排印）** | Fork `jub0t/Concat`（保留 AGPL-3.0 声明与源码变更记录）；打通 macOS arm64 本地构建；落地中文字体预设、竖屏安全区、`captions_import_srt` 与字幕轨滚动修复 | 3–5 天 | T6 9 项回归全过 + 新增竖屏长中文标题/SRT 导入自动验收截图 0 截断 |
| **Phase 2（Studio 双向闭环）** | 补只读 `timeline_read`（消除 `concat_project_in_use`）、顶栏「导出并回传制作台」、`media_relink` 动效原位刷新 | 3–5 天 | 不关 Concat 窗口完成回读与成片回传；修改动效文案后时间线 1 键刷新 |
| **Phase 3（主力切换与收尾）** | 真实口播 + Vlog 双线真人精修验收通过；Studio 默认编辑器由 `otio_kdenlive` 切至 `concat`；ChatCut/OpenFilm/OpenChatCut 归档降级 | 1–2 天 | 双线交付验收卡 PASS；`check-delivery` 全绿 |

## 4. 开源合规与边界

- **AGPL-3.0 合规**：Concat 采用 AGPL-3.0 协议；二次开发限定在本机桌面端运行，所有对 Fork 源码的改动保留在公开/可追溯的 Fork 仓库与许可证头中，不混入闭源私有密钥或业务数据。
- **进程与安全边界**：Concat 仅在用户本机 Mac 运行；MCP 仍受 `CONCAT_MCP_ROOTS` 白名单约束，只允许读写当前作品目录；回传接口只绑定 `127.0.0.1` 并校验 `project_id + project_revision + CSRF/nonce`。

## 5. 本轮 100% 落地清单（2026-11-28）

| 缺口 / 阶段 | 落地位置 | 核心改动 |
| --- | --- | --- |
| **P0 · 多素材 Vlog EDL 适配器** | `scripts/edit_backends/editors/concat_adapter.py`、`concat_mcp.py`、`studio/roughcut/drafts.py`、`application.py`、`roughcut_capabilities.py` | 实现 `generate_from_edl`（多镜头视频 + 照片代理 + J-Cut 提前进声 + 现场声铺底 + 多首配乐 + 音量 Ducking 关键帧 + 帧级回读校验），解锁 `concat` 粗剪能力与一键打开精修 |
| **P0 · 中文字幕/标题排印 + SRT 导入** | `Concat/src/crates/concat-mcp/src/tools.rs` | 新增原生 `captions_import_srt` MCP 工具（UTF-8 SRT 解析，不再误导入为音频）；CJK 标题自动采用 `PingFang SC` + 竖屏安全字号 `0.058` + `maxWidth: 0.86`；CJK 字幕统一 `PingFang SC` |
| **P1 · 免锁只读回读 + 一键回传制作台** | `Concat/src/crates/concat-api/src/{message.rs,lib.rs}`、`concat-mcp/src/tools.rs`、`concat/ui/{title-bar.slint,app.slint}`、`concat/src/panes/export.rs`、`studio/server.py` | 新增 `project.snapshot` / `timeline_read(readonly=true)`，窗口打开工程时回读零锁冲突；顶栏新增「导出并回传制作台」读取 `.studio-return.json`，回传本机 `127.0.0.1` `POST /api/concat/return` 并执行 nonce + `ffprobe` 核验 |
| **P1 · 直出透明动效原位热替换** | `Concat/src/crates/concat-mcp/src/tools.rs`、`scripts/edit_backends/editors/concat_adapter.py` | 暴露 `media_relink` MCP 工具（基于 `clips.replace`）与适配器 `relink_overlay()`，原位替换重渲的 ProRes 4444 MOV 而不改动时间线入出点 |
| **P2 · 简体中文默认界面 + 字幕轨裁切修复** | `Concat/src/crates/concat/src/studio.rs`、`ui/workspace/timeline-pane.slint`、`locales/{en,zh-Hans}.json` | 默认启用 `zh-Hans` 简体中文界面；桌面时间线滚动锚定顶部消除字幕轨上缘半截裁切；新增 `Concat/scripts/package-macos-local.sh` 打包安装 `/Applications/Concat.app` |
