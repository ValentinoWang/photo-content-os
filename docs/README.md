# 规范子文档索引

本目录承载本地素材系统的执行总纲、执行细则和少量日常使用指南。`media-workflow.md` 保留术语、总口径、素材决策表入口和索引；`01` 到 `06` 子文档承载详细 SOP，`07` 承载素材决策表，`08` 承载按入口场景写成的使用指南。

这里是 Mac 本机执行规则，不放 Obsidian 协议入口。Obsidian 侧的 `06_技术栈与自动化/腾讯云OpenClaw与MAC_OpenClaw本地素材协同流转规范.md` 留在自媒体库中，负责腾讯云 OpenClaw、Mac OpenClaw、项目包和任务队列的交接说明；本地 docs 与它通过 `scripts/check_obsidian_doc_sync.py` 保持同步。

编号规则：`00` 是本地执行总纲；一级制度子文档使用 `01` 到 `06`；素材决策表目录使用 `decision-tables/`，目录内文档使用 `07.xx`；使用指南目录使用 `usage-guides/`，目录内文档使用 `08.xx`。其中 `08.xx` 对应具体使用情形，不是普通章节号。

| 文档 / 目录 | 层级 | 责任 |
| --- | --- | --- |
| media-workflow.md | 本地执行总纲 | 本机素材、剪映、HyperFrames、iCloud、阿里云盘、归档的最高层规则 |
| terminology-and-layout.md | 一级子文档 | L1-L4、项目根、项目 L3 源文件、80 精选副本、资产库等术语 |
| platform-and-cloud-boundaries.md | 一级子文档 | Mac、iCloud、阿里云盘、移动硬盘、平台边界 |
| project-materials.md | 一级子文档 | 项目目录树、素材进入 Mac、Wink/DJI/Insta、L3 和命名规则 |
| icloud-photos.md | 一级子文档 | 80 子目录、iCloud 照片、iPhone 同步、Live Photo 入库 |
| editing-and-hyperframes.md | 一级子文档 | 标准剪辑交接、可编辑时间线、真实剪映草稿边界、HyperFrames 源工程和导出素材 |
| automation-checklist.md | 一级子文档 | 拍摄后流程、AI 分析、additions、重复照片、复用纪念资产、检查清单 |
| decision-tables/ | 素材决策表目录 | 素材保存、iCloud 入库、iPhone 同步、资产库登记、连拍保留、纪念素材等高频情形，内部文档统一使用 `07.xx` 编号 |
| usage-guides/ | 具体情形使用指南目录 | 从具体入口出发的操作指南，例如 `08.01` 表示“已有 tags / 灵感 / 拍摄素材时如何启动内容并落盘” |
| architecture/footage-text-to-planning.md | 技术说明 | 拍的素材变成文字、传到策划台、再点回来看那几秒：编号、约定、代码在哪 |

兄弟目录 `../templates/` 放可复制模板：事件批次、正式项目、资产卡片、剪映草稿记录、交付包、冷归档包和发布后归档索引卡。模板只用于起步复制，不承载真实素材。
