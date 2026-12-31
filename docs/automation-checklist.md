# 自动化脚本、重复筛选与检查清单

> **现行口径（2026-12-25 台北时间对齐代码）**：相关说明见 [术语与目录层级](terminology-and-layout.md) · [术语清单](terminology-manifest.json) · [项目目录与素材处理](project-materials.md) · [平台职责与云端边界](platform-and-cloud-boundaries.md) · [iCloud 照片入库](icloud-photos.md) · [素材高频情形决策表](decision-tables/frequent-decisions.md)。

## 十六、每次拍摄后的执行顺序

### 状态机速览

```mermaid
flowchart TD
    subgraph Legend["图例"]
        direction LR
        HumanLegend["人：复制 / 判断 / 剪映 / 发布"]
        OpenClawLegend["OpenClaw：分析 / 合并 / 生成 / 质检"]
        StorageLegend["目录/产物：素材位置或输出结果"]
    end

    Start(["开始"])
    Draft{"人：判断 Obsidian<br/>是否已有项目包？"}
    Batch["目录/产物：inbox<br/>事件批次"]
    IntakeRead["OpenClaw：读取批次说明 / 初稿路径 / 素材元数据<br/>提出目标项目建议"]
    ConfirmProject{"人：确认目标项目<br/>和主题集合？"}
    EnsureProject["OpenClaw：ensure_project_structure.py<br/>补齐项目结构"]
    Project["目录/产物：projects<br/>正式项目"]
    Analyze["OpenClaw：run_analyze_project.sh<br/>生成 ai-analysis"]
    Add{"人：是否有补充素材？"}
    AddDir["人：把补充素材放入<br/>项目目录 / additions"]
    Merge["OpenClaw：run_additions_merge.sh<br/>合并并重跑"]
    Plan["OpenClaw：融合 brief / script / task / 素材证据<br/>生成 Storyboard / EDL / import pack"]
    Motion{"人：是否需要包装素材？"}
    HyperFrames["人 + HyperFrames：制作包装<br/>源工程 90 / 导出 91"]
    Jianying["人：剪映人工精剪"]
    Output["目录/产物：output<br/>V1 / V2 / Final"]
    Review["OpenClaw：local_output_review<br/>成片质检"]
    Final{"人：确认 Final？"}
    Done(["final_ready"])

    Start --> Draft
    Draft -- "有：批次说明引用项目ID和路径" --> Batch
    Draft -- "无：先按事件收素材" --> Batch
    Batch --> IntakeRead --> ConfirmProject --> EnsureProject --> Project --> Analyze --> Add
    Add -- "有" --> AddDir --> Merge --> Analyze
    Add -- "没有 / 已合并" --> Plan --> Motion
    Motion -- "需要" --> HyperFrames -- "导出媒体进剪映" --> Jianying
    Motion -- "不需要" --> Jianying
    Jianying --> Output --> Review --> Final
    Final -- "返修" --> Jianying
    Final -- "确认" --> Done

    classDef decision fill:#fff7ed,stroke:#f97316,color:#7c2d12,stroke-width:1px
    classDef storage fill:#eef2ff,stroke:#7c3aed,color:#111827,stroke-width:1px
    classDef openclaw fill:#ecfdf5,stroke:#059669,color:#064e3b,stroke-width:1px
    classDef human fill:#f8fafc,stroke:#64748b,color:#334155,stroke-width:1px
    classDef done fill:#fefce8,stroke:#ca8a04,color:#713f12,stroke-width:1px
    class HumanLegend,AddDir,HyperFrames,Jianying human
    class OpenClawLegend,IntakeRead,EnsureProject,Analyze,Merge,Plan,Review openclaw
    class StorageLegend,Batch,Project,Output storage
    class Draft,ConfirmProject,Add,Motion,Final decision
    class Start,Done done
```

### 数据流转总表

| 阶段 | 素材位置 | 工具 / 系统 | OpenClaw 责任 | 人工责任 |
| --- | --- | --- | --- | --- |
| 云端创意初稿 | Obsidian `08_内容项目/项目ID/01_idea_card.md`、`02_project_brief.md`、`04_script.md` | 腾讯云 OpenClaw、Obsidian | 把想法变项目包和 task，不要求提前知道 Mac 本地素材全路径 | 决定是否要做，必要时把 Obsidian 项目ID / 初稿路径写入批次说明 |
| 新素材进入 | `inbox/YYYYMMDD_事件名_待整理/` | Finder、AirDrop、图像捕捉、读卡器 | 先读批次说明，再读取 brief/script，结合素材元数据判断目标项目 | 复制素材，补最小事实和无法自动判断的信息 |
| 项目收口 | `projects/主题集合/项目目录/` | `ensure_project_structure.py`、`run_analyze_project.sh` | 建结构、生成 manifest、识别 Raw / 低清 / Live Photo / 360 / 录屏 / 外部包 | 确认项目名、主题集合、明显误分 |
| 增量补充 | `projects/主题集合/项目目录/additions/` | `run_additions_merge.sh` | 扫描增量、抽帧/预览、生成并执行合并计划 | 把补充素材放进正确项目的 `additions`，处理 blocked 项 |
| 处理加工 | `work-cache/`、项目内容目录 | Wink、DJI Studio、Insta360 Studio、HyperFrames | 记录处理需求，重跑分析，校验输出是否回填 | 修复、增强、全景重构、选择可用输出 |
| 素材匹配与创作编排 | Obsidian 项目包、`ai-analysis/`、项目素材 | Mac OpenClaw Runner、Codex | 融合腾讯云初稿、本地素材清单、关键帧和脚本，生成素材匹配、分镜、EDL、native import pack、字幕包 | 决定叙事、审美、节奏、剪辑方向；必要时让腾讯云修订脚本 |
| HyperFrames 包装 | `draft-project/hyperframes/`、`output/hyperframes/` | HyperFrames | 可读取脚本/分镜，生成标题卡、信息卡、图文动画、透明叠加素材 | 确认包装风格，把导出媒体放进剪映 |
| 剪映制作 | `jianying-drafts/`、`draft-project/jianying/` | 剪映 Mac | 提供人工二创辅助包和导入说明 | 导入、拖时间线、调音乐字幕封面、官方备份 |
| 成片复核 | `output/v1/v2/final/` | `local_output_review` | 输出质检报告、问题证据、状态建议 | 决定返修、Final、发布 |
| 精选入库 | `icloud-selected/` | iCloud 照片 | 检查精选目录和入库清单 | 选择长期精选并手动导入 iCloud 照片 |
| 发布后与第二份 | `素材归档/`、登记的外接盘 | `archive_replica.py`、`work_copies.py`、`archive_eviction.py` | 自动存第二份并读回比对指纹；没插标「还差一份」；放不下写还差多少 | 发布满一个月只提醒清作品副本；电脑归档原片需另两块盘核对加两个剪辑软件重开演练 |

每次拍完，固定走下面这套流程：

```text
1. 所有素材进入 Mac
2. 在 inbox 下按事件 / 主题 / 拍摄批次建目录，例如 YYYYMMDD_毕业典礼_待整理
3. 在事件批次内放入素材；可以平铺，也可以保留 AirDrop、SD 卡、网盘下载、zip 解压后自带的原始文件夹，不强制按来源建标准子目录
4. 写或补齐 batch-notes.md：人只写云端项目引用、本地素材批次、目标项目和特别注意；OpenClaw 负责读取并融合
5. 没有云端 task 但已有 Obsidian 项目ID时，运行 `link_batch_to_content_project.py` 生成 `ai-analysis/content_os_link.yaml`
6. 根据事件批次说明创建或找到对应正式项目目录：主题集合/YYYYMM_主题_叙事关键词
7. Codex / 脚本扫描素材并识别 Live Photo、360 原始组、录屏、外部交付包、普通照片 / 视频等技术来源
8. 项目级技术源素材进入 raw-vault；已归场景但待处理素材进入 L3/raw-pending
9. 普通可用素材和已确认保留的 Live Photo 同名原始组进入对应 L3
10. DJI 全景默认用 DJI Studio 重构；只有进入 Premiere / DaVinci 专业剪辑时才用 DJI Reframe 插件
11. Insta 全景用 Insta360 Studio 重构
12. 照片副本用 Wink Mac 版修复
13. 视频副本用 Wink Mac 版增强 / 防抖 / 降噪
14. 修复图、增强视频、重构视频回填 L3 根部
15. 运行 scripts/run_analyze_project.sh 生成 ai-analysis，并先完成 Raw / 低清 / 低质判别校验
16. 如果存在二筛增量素材，先放入 `additions`，运行 10 一键合并回正式项目；只有需要预览时才加 `--plan`
16. 根据 prompt / summary 判断素材价值、Wink 需求、剪辑用途和 80 入库价值
17. 把 AI 分析结论回填 readme.md、素材整理记录、工程说明或项目总览
18. 如果需要动态包装，HyperFrames 源工程进入 draft-project/HyperFrames，导出素材进入 output/HyperFrames 或回填 L3
19. 剪映 Mac 端调用 L3 根部素材、native_import_pack 和 HyperFrames 导出素材进行人工精剪
20. 真实剪映草稿留在本机活动草稿区；关键版本用剪映官方备份 / 打包工程放入 draft-project/jianying/official-backups
21. 输出 V1 / V2 / Final 到 output
22. 对候选成片执行 local_output_review，本地质检只能推进到 output_reviewed
23. 人工确认最终版本后，项目才进入 final_ready
24. 长期值得展示的内容复制到 icloud-selected
25. 从 80 文件夹导入 iCloud 照片；Live Photo 入库时 HEIC + MOV + XMP 同名组必须一起复制、一起导入
26. 更新 aliyun-sync-manifest.md 和 sync-ready 检查清单
27. 阿里云盘单向上传整理后项目镜像
28. 写入 `library/project-archive-index/YYYYMMDD_项目名.archive.md`
29. 原片统一归档到 `素材归档/<年份>/<日期>_<地点>_<事件>/`，名字按「日期_地点_事件_画面_序号」，状态另存标签；同盘归档走克隆，几乎不多占地方；iCloud 占位文件不收；三档里废的点一次确认才删（`scripts/intake/footage_tiers.py`）
30. 自动存第二份已经接上：插上外接盘自己存并逐个读回比对指纹，两份别放同一块盘，放不下会写还差多少，没插照样归档并标「还差一份」（`scripts/intake/archive_replica.py`）。发布满一个月只提醒清作品副本（`scripts/intake/work_copies.py`），归档原片还在随时能放回；电脑上的归档原片要另两块独立盘核对且两个不同剪辑软件通过重开演练才移进 30 天可恢复删除区（`scripts/intake/archive_eviction.py`）
```

### AI 分析脚本闭环

脚本目录固定为：

```text
scripts/
```

日常说“OpenClaw 脚本”，主要指这些入口：

| 目的 | 脚本 / 命令 |
| --- | --- |
| 补齐项目结构 | `python3 scripts/intake/ensure_project_structure.py "项目目录"` |
| 分析正式项目 | `./scripts/run_analyze_project.sh "项目目录"` |
| 只扫描素材清单 | `python3 scripts/media_ops/scan_media_manifest.py "项目目录"` |
| 合并补充素材 | `./scripts/run_additions_merge.sh "项目目录"` |
| 预览补充素材合并计划 | `./scripts/run_additions_merge.sh "项目目录" --plan` |
| 重命名单个素材 | `python3 scripts/media_ops/rename_media_file.py "项目目录" "项目内相对路径"` |
| 执行腾讯云派发任务 | `python3 mac_openclaw_runner.py run-task task_YYYYMMDD_NNN` |
| 检查本地 / Obsidian 文档同步 | `python3 scripts/check_obsidian_doc_sync.py` |

对单个项目运行：

```bash
./scripts/run_analyze_project.sh "项目文件夹路径"
```

如果需要同时提取音频，为后续转写准备：

```bash
./scripts/run_analyze_project.sh "项目文件夹路径" --audio
```

脚本输出到项目内部：

```text
ai-analysis/
├── media-manifest.json
├── media-decision-warnings.md
├── keyframes/
├── audio/
├── prompts/
├── summaries/
├── user-intent-notes.md
├── visual-similarity-groups.md
├── additions-merge-plan.md
├── additions-merge-plan.json
└── project-overview.md
```

素材内容信息的正式保存位置：

```text
ai-analysis/media-manifest.json
= 文件级清单：相对路径、类型、尺寸、时长、拍摄时间、生命周期状态、Live Photo / Raw / 80 等判别

ai-analysis/keyframes/
= 视频关键帧证据，用于 LLM / 人工判断画面人物、场景、动作和可剪辑价值

ai-analysis/summaries/
= 分批内容概述、场景判断、人物呈现、素材用途建议

ai-analysis/project-overview.md
= 项目级总览：叙事结构、主要场景、人物呈现、可复用价值、后续处理建议

ai-analysis/prompts/
= 本项目实际使用或待使用的 prompt，不是最终结论，但保留判断依据

ai-analysis/user-intent-notes.md
= 用户/创作者明确说过的素材意图，例如某张图用于表达设备不便捷性、创作幕后、准备成本或人物分心；生成 prompt 时必须优先注入

material-organization.md
= 已执行的移动、改名、合并、发放、复用登记等操作日志

readme.md
= 项目给人看的简明入口说明
```

`项目根/work-cache` 只保存加工副本和临时输出，不保存素材内容判断的唯一事实；内容事实以 `ai-analysis`、`material-organization.md` 和 `readme.md` 为准。

闭环关系是：

```text
docs/media-workflow.md 规定目录、命名、筛选、精选、同步
↓
scripts/ 按大纲扫描 L3 / Raw / 80 / Output
↓
validate_media_decisions.py 校验 Raw 原因、低清证据和模糊命名
↓
ai-analysis 生成清单、关键帧、prompt、summary
↓
AI 生成分析、归类、提示和校验；人工决定发布、删除和最终精选
↓
结论回填 readme.md、素材整理记录、draft-project/project-notes.md、aliyun-sync-manifest.md
↓
每日检查清单再次验证项目是否符合大纲
```

`ai-analysis` 是分析资产，不是 iCloud 照片精选库，也不是jianying。它可以随项目同步做长期参考，但外包交付时默认不需要提供，除非对方也参与素材筛选或内容策划。

AI 职责边界固定为：

```text
AI 可以做：
内容概述
场景判断
命名建议
Raw 判别提醒
重复组联系表
Wink 需求建议
iCloud 入库建议

AI 不直接做：
最终删除
公开发布确认
人物是否好看确认
是否代表本人意愿
是否最终进入 iCloud 照片
```

一句话：AI 负责分析、归类、提示、校验；人工负责发布、删除、最终精选。

### 二次筛选additions素材规则

`additions` 是第二遍筛选后发现的增量素材入口，不是正式项目目录，也不是项目镜像结构。

### batch-notes.md 与腾讯云初稿融合

`batch-notes.md` 的写入责任：

```text
人负责：
事件、地点、人物、时间范围、目标项目、特别注意、明显不能自动判断的背景

腾讯云 OpenClaw 负责：
idea card、project brief、脚本初稿、发布方向、账号策略

Mac OpenClaw 负责：
读取批次说明、素材文件、Obsidian 初稿路径、task、项目 ai-analysis 后融合判断
```

“腾讯云初稿已经在 Obsidian 里”的判定：

| 判定项 | 路径 |
| --- | --- |
| 选题卡 | `08_内容项目/项目ID/01_idea_card.md` |
| 项目 brief | `08_内容项目/项目ID/02_project_brief.md` |
| 脚本初稿 | `08_内容项目/项目ID/04_script.md` |
| 云端派发任务 | `98_Agent任务队列/01_cloud_to_mac_ready/task_*.yaml` |
| 轻量绑定任务 | `openclaw-queue/cloud_to_mac/run_*.json` |

这些路径由 Obsidian Content OS 规则确定：`自媒体入口.md` 定义项目包与任务队列，`06_技术栈与自动化/腾讯云OpenClaw与MAC_OpenClaw本地素材协同流转规范.md` 定义本地素材流转，`06_技术栈与自动化/260626-OpenClaw Bot标签能力归档与创作拍摄执行规范.md` 定义腾讯云创作/拍摄执行入口。

推荐字段：

```markdown
# YYYYMMDD_事件名_待整理

## 云端项目引用

Obsidian 项目ID：

腾讯云初稿路径：
- 01_idea_card:
- 02_project_brief:
- 04_script:
- task:

## 本地素材批次

事件：
地点：
人物：
时间范围：
素材来源：
本地素材批次：
目标项目：
这批素材可能服务的内容：
必须保留 / 特别注意：
不确定的地方：
临时初稿摘录：
```

如果初稿已经进入 Obsidian，优先写项目ID和路径；如果只是聊天记录或临时文本，才把关键段落粘贴到“临时初稿摘录”。批次说明不是最终归类结论，最终归类以后续 manifest、关键帧、brief、script 和人工确认共同决定。

读取顺序：

```text
batch-notes.md
-> 08_内容项目/{project_id}/02_project_brief.md
-> 08_内容项目/{project_id}/04_script.md
-> 当前批次素材元数据、关键帧、manifest
-> 素材匹配报告 / Storyboard / EDL / native import pack
```

四种入口：

| 入口 | 命令 | 结果 |
| --- | --- | --- |
| 云端已派 task | `python3 mac_openclaw_runner.py run-task task_YYYYMMDD_NNN` | 直接按 task 生成结果 |
| 没有 task，但批次说明有 Obsidian 项目ID | `python3 scripts/intake/link_batch_to_content_project.py "inbox/YYYYMMDD_事件名_待整理"` | 生成 `ai-analysis/content_os_link.yaml`，给后续分析和匹配读取 |
| 旧任务层需要进入本地素材处理 | `python3 scripts/bridge/enqueue_openclaw_queue_job.py task_YYYYMMDD_NNN --process` | 从 `98_Agent任务队列` 生成本机 `openclaw-queue` JSON，并立即交给执行层 |
| 云端 ready 队列自动开工 | `python3 scripts/bridge/enqueue_openclaw_queue_job.py --all-ready --process` 或 `--watch --process --interval 10` | 云端任务单同步到 `98_Agent任务队列` 后自动桥接；缺少 Inbox 批次壳时自动创建 |
| 腾讯云只下发轻量 run 绑定 | `python3 scripts/bridge/process_openclaw_queue.py --once` 或 `--watch --interval 10` | 生成 `openclaw/link.json`、`status.json` 和 `openclaw-queue/mac_to_cloud/*.result.json` |

正式跨设备同步走 Obsidian vault 里的 `98_Agent任务队列`，Mac 再桥接到本机 `openclaw-queue`。不要同步整个 `inbox`，原始照片和视频仍然留在 Mac 本地。

边界固定为：

```text
98_Agent任务队列 = 任务层 / 协议层 / 文档层
openclaw-queue = 执行层 / 素材层 / 控制层
```

如果 task 带 `inputs.content_os_link_path`，Mac Runner 必须校验这个 link 是 `brief_ready`、project_id 一致、没有缺失项目包文件；校验通过后才生成素材匹配、Storyboard、EDL 和 local_assets。

Mac 回写才是腾讯云可继续使用的“本地事实”：

```text
08_内容项目/{project_id}/03_material_match_report.md
08_内容项目/{project_id}/05_storyboard.md
08_内容项目/{project_id}/06_edit_decision_list.json
08_内容项目/{project_id}/08_local_assets.md
98_Agent任务队列/02_mac_to_cloud_results/result_*.yaml
openclaw-queue/mac_to_cloud/run_*.result.json
```

腾讯云后续只能基于这些回写结果改 `04_script.md` 和 `09_publish_pack.md`，不能直接推断 Mac 目录。

状态定义：

| 状态 | 含义 |
| --- | --- |
| `pending_cloud_brief` | 有素材，但还没有云端项目包或项目包缺关键文件 |
| `brief_ready` | 云端项目包已有，批次已能链接到 brief/script |
| `materials_analyzed` | 本地素材已分析 |
| `materials_matched` | 素材已和 brief/script 匹配 |
| `storyboard_ready` | 分镜 / EDL 已出 |

补充素材按下面分流：

| 情况 | 放置位置 | 处理方式 |
| --- | --- | --- |
| 还不知道属于哪个项目 | `inbox/YYYYMMDD_事件名_待整理/` | 写 `batch-notes.md`，先让 OpenClaw 判断事件和目标项目 |
| 已经知道属于某个项目 | `projects/主题集合/项目目录/additions/` | 运行 `./scripts/run_additions_merge.sh "projects/主题集合/项目目录"` |
| 只想给已在项目里的素材改名 | 原内容目录 | 走 `rename_media_file.py`，不经过 `additions` |
| 修复 / 增强 / 全景重构输出 | `项目根/work-cache/` 或处理软件输出目录 | 人确认可用后回填项目内容目录、`output` 或 `icloud-selected` |

它可以是大杂烩：

```text
可以混放照片、视频、录屏、Live Photo 半组、后补素材、未命名素材
可以暂时保留相机原文件名
可以不预先人工归入 L3
```

但它不能直接进入剪辑、iCloud 照片或阿里云盘正式同步判断。所有 `additions` 素材必须先经过脚本二次分类、命名和 Raw 判别；只有显式 `--plan` 或脚本阻断项才需要人工确认。

抽象流程：

```text
additions
↓
run_additions_merge.sh 调用 08 扫描增量素材
↓
读取文件名、格式、时长、分辨率、GPS、创建时间
↓
读取显式文件名/元数据，并为泛名素材生成视频关键帧、图片预览图、Live Photo 组级证据和 LLM 判读 prompt
↓
输出 additions-merge-plan.md / additions-merge-plan.json / additions-llm-review-prompt.md
↓
默认检查是否存在 blocked 阻断项；如显式 `--plan`，则停在人工确认
↓
run_additions_merge.sh 调用 09 执行已确认计划
↓
素材移动到正式项目 L3 / raw-pending / 80 / 其他目标位置
↓
正式项目重新运行 run_analyze_project.sh
↓
回填 readme.md、素材整理记录、工程说明和同步记录
```

`additions` 的处理原则：

```text
1. additions固定放在正式项目内：项目/additions
2. 日常只把目标项目目录传给 10，由脚本自动定位 项目/additions
3. 10 默认执行合并、重跑分析并清空additions目录
4. 只有显式加 `--plan` 时，10 才只生成计划、不移动文件
5. 08 只生成计划，不移动文件
6. 09 只执行已确认计划，不直接猜测合并
7. 08/09/10/12 都必须校验additions目录等于 项目/additions，避免误用上一级同名目录
8. additions不参与剪辑、不进入 iCloud 照片、不进入阿里云盘镜像
9. 原始相机名不等于必须进 Raw；泛名素材要先生成关键帧/预览图/联系表，再由 LLM 或人工结合项目 prompt 判读后改成人话命名并归入对应 L3
10. Live Photo 增量素材必须保持 HEIC / MOV / XMP 同名不同后缀，不能拆名合并
11. 文件名和元数据不够判断时，视频必须抽关键帧、图片必须生成预览图、Live Photo 必须按组继承证据；脚本不按颜色或内置视觉启发式直接判断田径跑道、跑道自拍、成绩表/名单等宏观语义
12. 合并后正式项目必须重新跑完整 AI 分析与判别校验
```

### 归档前后重命名规则

起名和改名分两段：

- **归档前起名**（`scripts/media_ops/rename_media_file.py`）：按「日期_地点_事件_画面_序号」出计划，`未修`、`待修复`、`待防抖`、`待降噪`、`待截取`、`待转码`、`待重构`、`太暗`、`模糊待选` 等状态和原因另存标签，不写进文件名。
- **归档后改名**（`scripts/media_ops/archive_rename.py`）：支持批量改名、改回原名、撤回，以及认出在访达里改过名的文件（按大小再按指纹）。只改名字，作品里照样认得；同一组（实况照片、RAW 和 JPG、全景关联组）自动一起改，不拆散；外接盘没插，等插上再改；目标已存在时不覆盖，读不到记录就停下并如实提示。

修好的放回来另存成一份（后缀 `_已修`），原片不动，换上以后能撤回（`scripts/media_ops/processing_history.py`）。

### 重复组合照筛选规则

合照、自拍合影、领奖合影、连续人像这类素材，不能按单张照片平铺管理，必须先成组，再定角色。

这里的目标不是把项目素材库压到最少，也不是让 AI 替用户挑高光；而是把照片并回清楚的主题目录，方便后续人工查看、合照发放和剪辑取用。

```text
重复组
↓
按场景/人物关系归类
↓
照片全部并入对应 L3 主题目录
↓
需要修复、待确认、不可直用的照片进入 raw-pending
↓
后续合照发放通过 93 合照发放目录by-name复制副本
```

命名规则：

```text
场景短名_G组号_补充序号_状态.后缀

20260515_兰大校运会_红墙团队领奖合影_01.jpg   （标签：未修）
20260515_兰大校运会_红墙团队领奖合影_02.jpg   （标签：未修）
```

普通 JPG 合照不使用 `_原片` 后缀，来源和未修状态另存标签和说明，不写进文件名。

项目归档层和精选发布层分开命名：

```text
L3 根部：
补充01 / 补充02 / 补充03
= 项目归档与人工复核

icloud-selected：
代表01 / 情绪01 / 封面候选01
= 最终精选与展示入库

group-photo-distribution：
by-name复制副本
= 发给具体人的按需分发区；不由主工作流自动创建
```

保留规则：

```text
L3 根部 = 项目可用照片区，可查看、可剪辑、可继续筛选，不代表 AI 已做高光筛选
raw-pending = 需要修复、待确认、不可直接使用的场景级照片
icloud-selected = 只接收 iCloudReady 精选成品
group-photo-distribution = 按需生成，只放by-name复制出的发放副本，不作为原始素材库
```

删除规则：

```text
项目素材库：以最大信息保留为主，不由 AI 建立删除候选区
合照发放：不靠 AI 判断谁值得保留，按人工确认的姓名清单复制副本
iCloud 照片：高度精选，只放真正值得长期回看的代表照、情绪照、封面图和成片
```

重复照片补充包进入 `additions` 时，不使用普通分类合并脚本，而使用：

```bash
python3 scripts/intake/select_repeat_photo_groups.py "正式项目目录" --plan
python3 scripts/intake/select_repeat_photo_groups.py "正式项目目录" --apply
```

`select_repeat_photo_groups.py` 的职责：

```text
1. 扫描 项目/additions 中的照片补充包
2. 生成联系表，方便按组归入主题目录
3. 生成 repeat_photo_selection_plan.json
4. 按计划移动照片：merge 到 L3 主题目录，raw 到 Raw
5. 追加 重复组合照筛选记录.md
6. 清空 additions 并重跑项目分析
```

合照发放不再依赖 AI 判断“备用”，而使用明确姓名清单生成副本：

```bash
python3 scripts/media_ops/distribute_group_photos_by_name.py "正式项目目录"
```

`distribute_group_photos_by_name.py` 读取 `group-photo-distribution/合照发放清单.csv`，把同一张合照复制到 `by-name/姓名/`，姓名为空或待确认的条目进入 `pending-names/`。

`group-photo-distribution` 不是分类分流目录，也不是主工作流常驻目录。只有需要把合照按人发给同学、老师或团队成员时，才运行 `distribute_group_photos_by_name.py` 生成它；平时项目素材仍留在 L3 主题目录中。

### 多重价值素材复用规则

有些素材既属于某个项目，又能作为长期通用素材使用，例如“校园人设”“颜值类”“口播前垫片”“转场氛围”。这类素材不复制源文件到处放，而采用：

```text
源文件归项目 L3 目录
↓
library 只登记复用索引
↓
常用调色 / Wink / 裁切成品再单独登记为可剪辑副本
```

登记脚本：

```bash
python3 scripts/intake/register_reusable_asset.py "正式项目目录" "项目内素材相对路径"
```

`register_reusable_asset.py` 会更新：

```text
library/Reusable_通用素材索引.md
library/Reusable_分类/*.asset.md
```

资产卡片必须写清源文件位置、复用标签、适合用途、建议截取和公开状态。这样一个素材可以同时具有“项目记录价值”和“通用复用价值”，但磁盘上仍只有一个源文件来源。

边界判断：

```text
仍然依赖项目语境、原始画面、人物关系、现场记录价值
= 留在 主题集合/具体项目/L3 目录

只是希望以后跨项目想起来能复用
= 不搬源文件，只在 library 登记资产卡片

已经加工成跨项目可直接使用的通用成品、模板、品牌资产、音效、字体
= 可以作为副本放入 library
```

因此 `library` 不是 `兰州大学` 的备份目录，也不是 iCloud 照片精选库；它是跨项目检索和复用入口。项目目录负责保存事实原件，资产库负责告诉未来的你“这段素材还能在哪里用”。

### 具体情形：连拍 / 重复照片 / 细微动作差异

例子：一次连拍 30 张，其中 20 张非常重复，10 张动作略有区别，5 张特别出彩；你判断 25 张大概率用不掉，但仍想保存。

处理规则：

```text
5 张特别出彩
-> 项目 L3 源文件保留
-> 复制精选副本到 icloud-selected/project-selected
-> 如果可做封面，再复制或导出成品到 icloud-selected/cover-candidates
-> 如果超脱项目本身有纪念价值，再复制到 icloud-selected/memorial

10 张动作略有区别
-> 放在项目对应 L3 内容目录
-> 用 补充01 / 补充02 / 动作变化01 / 情绪备选01 命名
-> 默认不进 iPhone，不进 80
-> 需要未来查找时，靠 L3 目录和素材整理记录找回

15-20 张近重复但想保存
-> 放入 raw-vault/连拍原始组_保留/组名/
-> 不进 iPhone
-> 不进 library
-> 归档后自动存第二份到外接盘（两份别放同一块盘；没插标「还差一份」）
```

推荐命名：

```text
20260515_兰大校运会_红墙合照连拍_01_已修.jpg   （标签：代表）
20260515_兰大校运会_红墙合照连拍_02.HEIC   （标签：未修、情绪）
20260515_兰大校运会_红墙合照连拍_03.HEIC   （标签：未修、补充）
20260515_兰大校运会_红墙合照连拍_04.HEIC   （标签：未修、动作变化）
```

近重复保留组：

```text
raw-vault/
└── 连拍原始组_保留/
    └── 红墙合照连拍_G01/
        ├── IMG_0001.HEIC
        ├── IMG_0002.HEIC
        └── readme.md
```

`连拍原始组_保留` 不是废片区，也不是精选区；它的意思是“这些素材不适合日常剪辑检索和手机同步，但我仍要保留原始信息”。

### 具体情形：未来可复用素材

未来可复用素材不等于必须进 iPhone，也不等于必须复制到资产库。

处理规则：

```text
项目 L3 源文件
-> 保留在原项目 L3
-> 用 register_reusable_asset.py 登记到 library
-> 如果只是未来想起来能用：只写资产卡片，不复制源文件
-> 如果已经加工成通用成品：把成品副本放入 library/对应分类
-> 如果手机上经常要调用：再复制一份到 icloud-selected/phone-reusable
```

判断：

```text
未来可能用于其他项目，但不常在手机上用
= 只登记资产卡片

经常要在 iPhone / 剪映移动端 / 小红书 App 里调用
= 进入 80/phone-reusable

已经做成品牌模板、片头、字幕样式、HyperFrames 组件、音效、封面模板
= 可以进入 library 成品副本区
```

### 具体情形：超脱项目本身的纪念素材

有些素材虽然来自某个项目，但价值已经超过项目本身，例如毕业照、重要合照、火炬手、重回母校、重要比赛瞬间、关键身份节点、非常珍贵的人物关系。

处理规则：

```text
项目 L3 源文件
-> 保留在原项目 L3，承担事实原件职责
-> 精选副本进入 icloud-selected/memorial
-> 导入 iCloud 照片后加入 纪念_主题名 相册
-> 在 library/memorial 写资产卡片
-> 归档后自动存第二份到外接盘；发布满一个月只提醒清作品副本，归档原片仍在
```

纪念素材不一定有复用价值。它可以不进 `Reusable_通用素材索引.md` 的普通复用分类，但应该进入 `memorial`，方便以后按人生节点找回。

### 主工作流自动建目录

主工作流必须先补齐项目空目录，再做扫描分析。这样新项目或半整理项目不会缺少加工区、输出区和同步检查区。

```bash
python3 scripts/intake/ensure_project_structure.py "正式项目目录"
```

`run_analyze_project.sh` 在扫描前会自动调用它。它只做结构准备，不移动、不复制、不改名素材。

拼图、调色、美颜等二次加工必须处理副本，不直接挪动 L3 原素材。以拼图为例：

```text
L3 根部原图
↓
复制选中图片到 项目根/work-cache/collage-assets/拼图主题_P01/
↓
拼图软件制作
↓
成品先输出到 项目根/work-cache/collage-exports/
↓
确认可用后，发布版进入 output/Final，长期回看精选再复制到 icloud-selected
```

所以 `collage-assets` 是输入副本区，`collage-exports` 是成品缓冲区；原图仍留在 L3 中承担素材库信息保留。

自动创建的项目内正式目录：

```text
icloud-selected/
├── project-selected/
├── cover-candidates/
├── memorial/
├── phone-reusable/
├── live-photo-groups/
├── final-output/
├── pending-review/
└── README.md

draft-project/
├── jianying/
│   ├── native-import-packs/
│   ├── official-backups/
│   ├── -draft-generation/
│   └── README.md
├── HyperFrames/
│   ├── src/
│   ├── render-logs/
│   └── README.md
├── project-notes.md
└── materials-used.md

output/
├── V1/
├── V2/
├── Final/
└── HyperFrames/

sync-ready/
├── sync-checklist.md
└── outsourcing-pack/

additions/
work-cache/
aliyun-sync-manifest.md
```

如需by-name发放合照，再由脚本生成：

```text
group-photo-distribution/
├── 合照发放清单.csv
├── by-name/
└── pending-names/
```

项目级 WorkCache 位于具体项目根内；脚本在每个正式项目中补齐：

```text
本地素材根/projects/主题集合/具体项目/work-cache/
├── wink-exports/
├── color-exports/
├── collage-assets/
├── collage-exports/
├── publishing-images/
├── dji-exports/
├── insta360-exports/
├── hyperframes-render-cache/
└── transcode/
```

执行示例：

```bash
./scripts/run_additions_merge.sh "目标正式项目目录"
```

只想先看计划时才执行：

```bash
./scripts/run_additions_merge.sh "目标正式项目目录" --plan
```

---


## 十七、每日检查清单

每天收工前检查：

```text
[ ] inbox 是否只剩按事件批次命名的待整理目录，而不是按来源混放？
[ ] 每个 Inbox 事件批次是否都有 batch-notes.md？
[ ] 每个项目 L3 根部是否都是可用素材？
[ ] raw-pending 是否只放不可直用素材？
[ ] Wink 输出是否已经回填 L3？
[ ] DJI 输出是否已经回填 L3？
[ ] Insta360 输出是否已经回填 L3？
[ ] icloud-selected 是否只放精选，且已归入 01_Project_Selected / 02_Cover / 03_Memorial / 04_Reusable / 05_LivePhoto / 06_Final 子目录？
[ ] group-photo-distribution 是否by-name生成发放副本？
[ ] Live Photo 原始组是否保持同名 HEIC / MOV / XMP 且未拆散？
[ ] additions 是否已经合并或暂缓，且未进入 iCloud 照片 / 阿里云盘镜像？
[ ] ai-analysis/media-manifest.json 是否已生成并反映当前 L3 / Raw / 80 状态？
[ ] ai-analysis/media-decision-warnings.md 是否通过，没有低清/低质/Raw 原因误判？
[ ] ai-analysis/keyframes、prompts、summaries 是否与当前素材同步？
[ ] 若存在additions目录，是否已经生成 additions_merge_plan 并完成确认或暂缓？
[ ] scripts/README.md 与 media-workflow.md 的闭环契约是否通过检查？
[ ] iCloud 照片是否没有未整理素材？
[ ] 剪映真实草稿是否只在本机活动草稿区或剪映官方本机目录，没有放在 iCloud / 移动硬盘上直接编辑？
[ ] jianying说明、导入包和官方备份包是否在 draft-project？
[ ] 剪映导出的 V1 / V2 / Final 是否在 output，封面 / 发布图是否按 WorkCache 或 80 规则放置，没有堆在 jianying-drafts？
[ ] HyperFrames 源工程是否在 draft-project/HyperFrames，导出素材是否在 output/HyperFrames 或已回填 L3？
[ ] 发布稳定后是否已经写入 library/project-archive-index 的归档索引卡？
[ ] 发布满一个月是否只提醒清作品副本？电脑上的归档原片只有在另两块独立盘核对且两个不同剪辑软件通过重开演练后才移进 30 天可恢复删除区。
[ ] 成片是否在 output？
[ ] 阿里云盘同步任务是否无失败？
[ ] aliyun-sync-manifest.md 是否更新？
```

---


## 十八、项目 README 模板

每个 L2 项目必须有：

```text
readme.md
```

模板如下：

```markdown
# 项目名称：2026-lzu-travel-and-sports

- 创建日期：2026-05-XX
- 主剪辑师：Down
- 项目状态：收录筛片 / 粗剪中 / 包装待审 / 已完结发布
- 主线叙事：清华全运会火炬手跨越 2000 公里回兰大参加校运会
- 采集来源 / 技术来源：iPhone / iPad / 相机卡 / DJI / Insta360 / 外部交付原包 / 录屏原始文件
- 按需中转盘：iCloud 云盘
- 远程镜像盘：阿里云盘
- 精选展示库：iCloud 照片
- 修复工具：Wink Mac 版
- 剪辑工具：剪映 Mac 版
- AI 动态包装：HyperFrames
- AI 分析脚本：scripts/run_analyze_project.sh

## 1. 根目录与项目目录说明

根目录级目录：

- projects/主题集合/具体项目：项目素材库，保存该项目的源文件、L3 分类、工程、输出和分析结果；合照发放目录只在需要by-name交付时生成
- library：跨项目通用素材索引、可复用成品副本和品牌资产；不是某个项目的 L3 目录，也不是项目源文件备份

- raw-vault：原始不可直用素材
- L3 内容目录：由 LLM/人工基于项目全局素材分析后确定，例如单一 400 米项目可以是“赛前候场与检录 / 起跑准备 / 400米比赛过程 / 赛后交流与成绩”；完整旅程项目也可以是“路上奔赴 / 赛前准备 / 比赛过程 / 合照互动 / 身份成果”。这些名字不是脚本固定模板。
- icloud-selected：最终进入 iCloud 照片的内容
- draft-project：jianying
- draft-project/HyperFrames：HyperFrames 源工程、prompt、组件配置和渲染记录
- output：成片输出
- output/HyperFrames：HyperFrames 导出的包装素材或候选片段
- sync-ready：远程同步检查与交付准备
- group-photo-distribution：按需生成的合照发放副本区，不是主分类目录
- ai-analysis：AI 素材分析清单、关键帧、prompt、summary 和项目总览

## 2. DJI 全景说明

- 原始文件位置：raw-vault/DJI360_原始全景_待重构/
- 处理软件：默认 DJI Studio；Premiere / DaVinci 工作流才用 DJI Reframe 插件
- 输出格式：9:16 / 16:9 / snapshot / flat360 master
- 输出位置：对应 L3 根部
- 精选位置：icloud-selected

## 3. Insta360 全景说明

- 原始文件位置：raw-vault/Insta360_原始全景_待重构/
- 注意事项：.insv / .lrv / 元数据文件不得拆散
- 处理软件：Insta360 Studio
- 输出格式：9:16 / 16:9 / snapshot
- 输出位置：对应 L3 根部
- 精选位置：icloud-selected

## 4. Wink 修复说明

- 源文件不动
- 只修副本
- 输出回填 L3 根部
- 长期展示内容复制到 icloud-selected
- 文件名使用 _Wink已修 / _Wink增强 / _Wink降噪 / _Wink防抖

## 5. Live Photo 说明

- 原始组必须同名：`画面_LIVE序号.HEIC` / `画面_LIVE序号.MOV` / `画面_LIVE序号.XMP`
- HEIC + MOV + XMP 必须同文件夹保留，不拆散
- XMP 只作为 IPTC / 标题 / 关键词等元数据辅助，不替代 HEIC + MOV 的原始关联
- Wink 修复图只作为衍生品，不覆盖原始 HEIC
- 回导照片 App 时，同名原始组必须一次性一起导入，并检查是否恢复为 Live Photo

## 6. AI 素材分析记录

- [ ] `scripts/run_analyze_project.sh` 已运行
- [ ] `ai-analysis/media-manifest.json` 已生成
- [ ] `ai-analysis/keyframes` 已生成
- [ ] `ai-analysis/prompts` 已生成
- [ ] `ai-analysis/summaries` 已生成
- [ ] `ai-analysis/project-overview.md` 已回填
- [ ] AI 分析结论已用于判断：是否进 80、是否需要 Wink、是否值得剪

## 7. iCloud 照片入库记录

- [ ] 封面候选已入库
- [ ] 精修合照已入库
- [ ] 发布成片已入库
- [ ] 高光回看视频已入库
- [ ] Live Photo 原始组已回导并检查
- [ ] Live Photo 关键帧已入库

## 8. 阿里云盘远程镜像记录

- 本地路径：
  /Users/vsiyo/Desktop/照片筛选/projects/2026-lzu-revisit/2026-lzu-travel-and-sports

- 云端路径：
  Creator_Media_RemoteMirror_阿里云盘/项目素材/2026-lzu-revisit/2026-lzu-travel-and-sports

- 同步模式：
  单向上传

- [ ] L3 可用素材已同步
- [ ] RawVault 已同步
- [ ] Wink 输出已同步
- [ ] DJI 输出已同步
- [ ] Insta360 输出已同步
- [ ] draft-project 已同步
- [ ] output 已同步
- [ ] icloud-selected已同步
- [ ] ai-analysis 清单、summary、plan、project_overview 已同步
- [ ] ai-analysis/keyframes 与 audio 已按空间情况同步或排除
- [ ] Live Photo HEIC/MOV/XMP 原始组已同步

## 9. 剪辑禁忌

- 不直接剪 RawVault 里的原始全景文件
- 不直接把 .insv / .lrv / DJI 原始全景文件丢给外包
- 不把未修图导入 iCloud 照片
- 不拆散 Live Photo 的 HEIC / MOV / XMP 原始组
- 不把 Wink 修复 JPG 和原 MOV 当作原生 Live Photo
- 不把 iCloud 照片当同步盘
- 不在阿里云盘端改名、移动、删除项目文件
- 不把 `项目根/work-cache` 同步成项目备份
- 不把 inbox 当长期素材库
- 不把 ai-analysis 当成剪辑工程或精选库
- 不把 HyperFrames 源工程当成剪映草稿
- 不把 native_import_pack 当成可靠自动粗剪
- 不把剪映真实草稿放在 iCloud 或移动硬盘上直接编辑

## 10. 操作日志

- [2026-05-XX]：iPhone 素材已导入 Mac
- [2026-05-XX]：Live Photo 已按 HEIC/MOV/XMP 同名原始组整理
- [2026-05-XX]：DJI 全景素材已导入 Mac，原始文件进入 RawVault
- [2026-05-XX]：Insta360 素材已导入 Mac，INSV/LRV 文件组成组保留
- [2026-05-XX]：Wink 修复完成，输出回填 L3
- [2026-05-XX]：AI 素材分析已完成，summary 已回填
- [2026-05-XX]：Final 成片导出，进入 output
- [2026-05-XX]：精选内容进入 icloud-selected
- [2026-05-XX]：iCloud 照片精选相册完成
- [2026-05-XX]：阿里云盘远程镜像检查完成
```

---


## 十九、最终执行口令

以后所有素材管理都按这一句执行：

> **原片统一归档到 `素材归档/<年份>/<日期>_<地点>_<事件>/`，名字按「日期_地点_事件_画面_序号」，状态另存标签；归档后可批量改名、改回原名、撤回。自动存第二份在外接盘，两份别放同一块盘；没插照样归档并标「还差一份」，插上后自己存并读回比对，放不下写还差多少；同盘归档走克隆。iCloud 占位文件不收。三档分「特别好 / 可能有用 / 建议删」，废的点一次才删。修好的另存 `_已修`，原片不动可撤回。发布满一个月只提醒清作品副本。**

[1]: https://apps.apple.com/us/app/wink-video-enhancer-editor/id1594288016 "‎Wink: Video Enhancer & Editor App - App Store"
[2]: https://www.dji.com/global/downloads/softwares/dji-studio?utm_source=chatgpt.com "DJI Studio - Download Center - DJI Global or Other Regions"
[3]: https://www.insta360.com/blog/tips/how-insv-vs-lrv-video-files-transfer-workflow.html "How Insta360 Video Files Work (INSV vs LRV) + Fast Transfer to Phone/PC/Mac"
[4]: https://www.aliyundrive.com/?utm_source=chatgpt.com "阿里云盘- 备份无忧整理有序·阿里巴巴集团出品"
[5]: https://support.apple.com/guide/mac-help/store-files-in-icloud-drive-mchle5a61431/mac "Store files in iCloud Drive on Mac - Apple Support"
[6]: https://help.aliyun.com/zh/pds/drive-and-photo-service-ent/user-guide/synchronous-backup "
    云与本地数据同步备份-同步备份-网盘与相册服务-阿里云
  "
[7]: https://support.apple.com/guide/mac-help/check-icloud-drive-file-folder-status-mac-mchlc994344b/mac "Check your iCloud Drive file and folder status on Mac - Apple Support"
[8]: https://support.apple.com/en-us/102179 "How to turn off iCloud Photos - Apple Support"
[9]: https://support.apple.com/guide/photos/export-photos-videos-slideshows-and-memories-pht6e157c5f/mac "Export photos, videos, slideshows, and memories on Mac - Apple Support"
[10]: https://support.apple.com/guide/photos/import-from-storage-devices-phtae4e05c67/mac "Import from storage devices and DVDs in Photos on Mac - Apple Support"
[11]: https://discussions.apple.com/thread/255584737 "Re-correlating .heic and .mov into Live Photo - Apple Support Community"
