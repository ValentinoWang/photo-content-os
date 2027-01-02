# 项目目录与素材处理

> **现行归档口径（2026-12-25 台北时间对齐代码）**
>
> - **原片统一归档**：路径为 `素材归档/<年份>/<日期>_<地点>_<事件>/`，同日同地点同事件的目录已有则追加序号；全景原始组等成组文件保留一层子目录。见 `scripts/intake/archive_batch.py`。
> - **起名与标签**：文件名格式为 `日期_地点_事件_画面_序号`，日期用 8 位数字（如 `20260515`）。`未修`、`待修复`、`待防抖`、`待降噪`、`待截取`、`待转码`、`待重构`、`太暗`、`模糊待选` 等状态和原因另存标签，不写进文件名。见 `scripts/media_ops/rename_media_file.py`。
> - **归档后还能改名**：支持批量改名、改回原名、撤回，以及认出在访达里改过名的文件。只改名字，作品里照样认得；实况照片、RAW 和 JPG 等同一组一起改；外接盘没插，等插上再改。见 `scripts/media_ops/archive_rename.py`。
> - **自动存第二份（已接上）**：第二份自动存在登记的外接盘上，两份别放在同一个地方（不同磁盘）。归档时外接盘没插也照样归档到电脑，并标「还差一份：外接盘副本」；插上后自己存，逐个读回来比对指纹，放不下会写还差多少。素材和归档在同一块盘上时走克隆，几乎不多占地方。见 `scripts/intake/archive_replica.py`、`studio/settings/second_copy.py`、`scripts/intake/clone_copy.py`。
> - **三档与废片**：分「特别好 / 可能有用 / 建议删」三档；废的点一次确认才删。电脑素材文件夹里的移进 30 天可恢复删除区；相机卡和外接盘上的不删原卡，只记可撤回的「不拷进来」。见 `scripts/intake/footage_tiers.py`。
> - **iCloud 占位文件不收**：还没完整下载到电脑的占位文件直接跳过，不读取也不归档。见 `scripts/intake/archive_batch.py`、`scripts/media_ops/scan_media_manifest.py`。
> - **修好的放回来**：另存成一份（后缀 `_已修`），原片不动，换上以后能撤回。见 `scripts/media_ops/processing_history.py`。
> - **清理分两种**：作品里的副本「移走」前重核指纹，归档原片还在，随时能放回（`scripts/intake/work_copies.py`）。**发布满一个月只提醒清作品副本**。电脑上的归档原片要清掉，必须另两块独立盘有新鲜核对副本且两个不同剪辑软件通过重开演练，才移进 30 天可恢复删除区（`scripts/intake/archive_eviction.py`）。
> - **读不到不瞎报**：配置、记录、清单或外接盘读不到时，如实报读不到或没插上，不当成没有或已完成。
> - **相关说明**：[术语与目录层级](terminology-and-layout.md) · [术语清单](terminology-manifest.json) · [平台职责与云端边界](platform-and-cloud-boundaries.md) · [iCloud 照片入库](icloud-photos.md) · [自动化与检查清单](automation-checklist.md) · [素材高频情形决策表](decision-tables/frequent-decisions.md)。

> 子文档定位：本文件承载执行细则；执行总纲只保留术语、总口径、决策表和索引。若与执行总纲冲突，以执行总纲和脚本契约检查为准。

## 四、全局目录树

这套系统由一个本地根目录和几个出口组成：

```text
制度工具根
= /Users/vsiyo/Desktop/照片筛选/
= 本地执行总纲、SOP、脚本、测试、schema 和运行器所在位置

本地素材根
= /Users/vsiyo/Desktop/照片筛选
= 存放素材、工程、输出、精选、同步记录和 AI 分析产物；根目录只保留日常入口和业务目录

项目根
= 本地素材根 / projects / 主题集合 / 具体项目
= 单个项目的正式目录
```

### 根目录级目录关系

唯一事实来源：

```text
本地素材根 / 制度工具根
├── 00_START_HERE_今天看这里.md
├── inbox     # 新素材入口
├── projects    # 项目工作区，主题集合统一放这里
├── library       # 跨项目资产库
├── jianying-drafts # 本机剪映真实草稿活动根
├── deliveries   # 对外交付区
├── archive
└── photo-content-os      # 制度细则、脚本、测试、schema、审计
```

`2026-lzu-revisit` 这类主题集合必须放在本地素材根的 `projects` 下面；具体项目再放在主题集合下面。当前事实位置是 `/Users/vsiyo/Desktop/照片筛选/projects/2026-lzu-revisit/2026-lzu-travel-and-sports`。

本地素材根标准结构为：

```text
/Users/vsiyo/Desktop/照片筛选
├── inbox
├── projects
│   └── 2026-lzu-revisit
│       └── 2026-lzu-travel-and-sports
│           └── work-cache
├── library
├── jianying-drafts
├── deliveries
├── archive
└── photo-content-os
```

`/Users/vsiyo/Desktop/照片筛选/projects/2026-lzu-revisit` 是当前规范位置，不再迁往 iCloud 云盘。

`projects/2026-lzu-revisit/...` 里的具体项目目录是源文件和项目上下文的来源地；`library` 是跨项目复用层。一个兰州大学素材如果有长期通用价值，默认做法是源文件仍留在项目 L3 目录，资产库只登记它的来源、标签、用途和建议截取。只有已经做成跨项目可直接剪辑的调色、裁切、Wink 修复、模板或品牌资产副本，才放进 `library` 作为独立可复用成品。

本地素材根整体建议保持为：

```text
📂 照片筛选
├── 📄 00_START_HERE_今天看这里.md
├── 📂 photo-content-os
│   ├── 📂 docs
│   │   ├── 📄 media-workflow.md
│   │   └── 📄 01-06 SOP 子文档
│   ├── 📂 scripts
│   ├── 📂 tests
│   └── 📂 schemas
├── 📂 inbox
│   ├── 📂 20260615_毕业典礼_待整理
│   │   ├── 📄 batch-notes.md
│   │   ├── 📄 IMG_0001.HEIC
│   │   ├── 📄 IMG_0001.MOV
│   │   └── 📄 ScreenRecording_原始.mp4
│   └── 📂 20260620_麦积山旅行_待整理
│       └── 📄 batch-notes.md
├── 📂 projects
│   └── 📂 2026-lzu-revisit
│       ├── 📂 2026-lzu-travel-and-sports
│       │   ├── 📄 readme.md
│       │   ├── 📄 aliyun-sync-manifest.md
│       │   ├── 📂 ai-analysis
│       │   │   ├── media-manifest.json
│       │   │   ├── media-decision-warnings.md
│       │   │   ├── keyframes
│       │   │   ├── audio
│       │   │   ├── prompts
│       │   │   │   ├── project-overview-prompt.md
│       │   │   │   └── project-l3-structure-prompt.md
│       │   │   ├── summaries
│       │   │   ├── user-intent-notes.md
│       │   │   ├── visual-similarity-groups.md
│       │   │   ├── l3-structure-plan.json
│       │   │   ├── additions-merge-plan.md
│       │   │   ├── additions-merge-plan.json
│       │   │   └── project-overview.md
│       │   ├── 📂 raw-vault
│       │   │   └── 📂 raw-pending
│       │   ├── 📂 01_由LLM全局分析确认的内容目录
│       │   ├── 📂 02_由LLM全局分析确认的内容目录
│       │   ├── 📂 03_由LLM全局分析确认的内容目录
│       │   ├── 📂 work-cache
│       │   │   ├── 📂 wink-exports
│       │   │   ├── 📂 color-exports
│       │   │   ├── 📂 collage-assets
│       │   │   ├── 📂 collage-exports
│       │   │   ├── 📂 publishing-images
│       │   │   ├── 📂 dji-exports
│       │   │   ├── 📂 insta360-exports
│       │   │   └── 📂 transcode
│       │   ├── 📂 icloud-selected
│       │   ├── 📂 draft-project
│       │   ├── 📂 output
│       │   ├── 📂 sync-ready
│       │   └── 📂 additions
│
├── 📂 library
│   ├── 📄 Reusable_通用素材索引.md
│   ├── 📂 B-Roll_Scenery
│   ├── 📂 Campus_校园空镜
│   ├── 📂 Music_SFX
│   ├── 📂 Fonts_Brand
│   ├── 📂 hyperframes-components
│   ├── 📂 memorial
│   ├── 📂 reusable-portraits
│   └── 📂 Reusable_封面模板
├── 📂 jianying-drafts
│   └── 📄 README.md
├── 📂 deliveries
│   ├── 📂 outsourcing
│   ├── 📂 photographer
│   └── 📂 client-review
│
└── 📂 archive
    └── 📂 2026-completed-projects
```

---


## 九、素材进入 Mac 的统一入口

所有素材先进入 `inbox`，但 Inbox 的第一层必须按事件、主题或拍摄批次建目录，不按来源建目录。

正确结构：

```text
inbox/
├── YYYYMMDD_事件名_待整理/
│   ├── batch-notes.md
│   ├── IMG_0001.HEIC
│   ├── IMG_0001.MOV
│   └── ScreenRecording_原始.mp4
└── YYYYMM_主题混合素材_待拆分/
    └── batch-notes.md
```

不要把毕业典礼、麦积山旅行、校运会、商业拍摄等不同事件因为同样来自 iPhone 或 AirDrop 就混在同一个来源目录里。反过来，同一个事件里的 iPhone、相机卡、360、录屏、外部交付文件也不必再手工拆成固定来源目录。

第一层事件批次用于回答：

```text
这批素材属于哪个事件？
它可能服务哪个创作主题？
未来会进入哪个正式项目？
```

来源 / 技术类型由 Codex 扫描时自动判断，用于回答：

```text
这些文件需要怎样处理？
是否有 Live Photo 同名组？
是否是相机卡原片？
是否是 360 原始组？
是否是外部交付包？
是否是录屏原始文件？
```

`batch-notes.md` 模板：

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
```

绑定到 Content OS 项目包时执行：

```bash
python3 scripts/intake/link_batch_to_content_project.py \
  "inbox/YYYYMMDD_事件名_待整理"
```

脚本会读取 Obsidian 项目ID，校验 `08_内容项目/{project_id}/01_idea_card.md`、`02_project_brief.md`、`04_script.md` 和可选 task，生成 `事件批次/ai-analysis/content_os_link.yaml`。没有项目ID或项目包缺文件时，本地状态是 `pending_cloud_brief`；项目包齐全时是 `brief_ready`。

事件批次内部不强制建来源子目录：

```text
可以直接平铺导入文件。
可以保留 AirDrop / SD 卡 / 网盘下载包 / zip 解压包原本带来的文件夹。
不需要为了来源手动创建 iPhone、相机卡、360、录屏等标准子目录。
```

需要特别处理的来源，由 Codex / 脚本从扩展名、元数据、文件名、目录名和关键帧中识别：

| 类型 | 识别后处理 |
| --- | --- |
| Live Photo 同名组 | 保持 HEIC / MOV / XMP 同组，不拆散 |
| 360 原始组 | 进入项目 `raw-vault`，重构后再剪 |
| 录屏原始文件 | 默认作为证据或参考源，能否剪辑后续判定 |
| 外部交付包 | 保留包边界，再拆入正式项目 |
| 普通照片 / 视频 | 按内容进入正式项目 L3 |

### 1. iPhone / iPad 素材

```text
iPhone / iPad 拍摄
↓
AirDrop / USB / 图像捕捉 / Finder 导入 Mac
↓
inbox/YYYYMMDD_事件名_待整理
↓
Mac 上筛选
↓
原始不可直用素材进入项目 RawVault
↓
可用素材进入对应 L3
↓
Wink 修复 / 增强
↓
精选进入 icloud-selected
↓
最终导入 iCloud 照片
```

实况照片 / Live Photo 第一次出现时可以并写，之后统一称为 Live Photo。Live Photo 按同名原始组管理：

```text
机场回头_LIVE01.HEIC
机场回头_LIVE01.MOV
机场回头_LIVE01.XMP
机场回头_LIVE01_关键帧_Wink已修.jpg
机场回头_LIVE01_MOV剪辑版.mp4
```

### Live Photo 导出 / 回导标准

从 Mac 照片 App 导出 Live Photo 时，统一使用：

```text
照片 App
↓
文件
↓
导出
↓
导出未修改的原片
↓
勾选 Export IPTC as XMP
```

导出后应该得到：

```text
IMG_1234.HEIC
IMG_1234.MOV
IMG_1234.XMP
```

整理进项目后改成：

```text
机场回头_LIVE01.HEIC
机场回头_LIVE01.MOV
机场回头_LIVE01.XMP
```

回导照片 App 时执行：

```text
把 HEIC + MOV + XMP 放在同一个文件夹
↓
一次性一起拖进照片 App
或 照片 App → 文件 → 导入
↓
检查是否恢复为 Live Photo
```

Live Photo 判断标准：

```text
静态好看 → 做封面 / 图文
动态有生命力 → 取 MOV 做转场 / 氛围镜头
两者都好 → HEIC + MOV + XMP 原始组都保留
无信息、无情绪、无画面价值 → 不进项目
```

Live Photo 衍生品规则：

```text
HEIC + MOV + XMP
= 可重新导回照片 App 的 Live Photo 原始组

关键帧_Wink已修.jpg
= 修复后的展示图，不再承担 Live Photo 原始结构

MOV剪辑版.mp4
= 用于剪映 / 抖音 / 小红书的视频素材
```

最重要的禁忌：

```text
不要用 Wink 修复后的 JPG 覆盖原始 HEIC
不要把 Wink 修复后的 JPG 和原来的 MOV 重新当作原生 Live Photo 管理
不要拆散同一个 Live Photo 的 HEIC / MOV / XMP
不要只把 MOV 或只把 HEIC 导回照片 App 后期待恢复 Live Photo
```

---


## 十、Wink Mac 版修复工作流

Wink 是统一修复入口。

Wink 暂存目录位于具体项目根内的 `work-cache/`：

```text
本地素材根/projects/主题集合/具体项目/work-cache/wink-exports
```

照片修复、人像美颜、视频增强、防抖、降噪等 Wink 输出都先放这里；确认可用后再回填项目 L3 根部或进入 `output` / `icloud-selected`。

### 基本原则

```text
原片不动，修好的另存成一份（后缀 _已修）
换上以后能撤回（scripts/media_ops/processing_history.py）
待修、待防抖等原因另存标签，不写进文件名
最终精选才进入 iCloud 照片
```

### 照片修复流程

```text
项目 L3 / raw-pending / 源文件
↓
复制副本到 项目根/work-cache/wink-exports
↓
Wink Mac 版修复
↓
输出修复图
↓
放回项目对应 L3 根部
↓
复制到 icloud-selected
↓
导入 iCloud 照片
↓
项目文件夹由阿里云盘单向远程镜像
```

### 视频增强流程

```text
项目 L3 / raw-pending / 原视频
↓
复制副本到 项目根/work-cache/wink-exports
↓
Wink 增强 / 防抖 / 降噪 / 画质提升
↓
输出增强视频
↓
放回项目对应 L3 根部
↓
需要发布或长期保存的复制到 icloud-selected
↓
Final 成片进入 output
↓
项目文件夹由阿里云盘单向远程镜像
```

### 命名示例

```text
同学合照_Wink已修.jpg
冲线抬头_关键帧_Wink已修.jpg
夜跑自拍视频_Wink增强_4K.mp4
人像采访_Wink降噪_防抖.mp4
封面候选_01_Wink已修.jpg
```

不允许：

```text
IMG_8851_final_final2.jpg
VID_20260515_wink_new_new.mp4
修复图最新版.jpg
真的最终版.mp4
```

---


## 十一、DJI 全景视频整理标准

DJI 全景素材分四类：

```text
1. 原始全景文件：只归档，不直接剪
2. Reframe 竖版：用于小红书 / 抖音 / 视频号
3. Reframe 横版：用于 B 站 / YouTube / 汇报视频
4. Snapshot 截帧：用于封面、图文、海报
```

### DJI 标准流程

```text
DJI 设备 / SD 卡（只读复制，不删原卡）
↓
按「日期_地点_事件_画面_序号」统一归档到 素材归档/<年份>/<日期>_<地点>_<事件>/（同组子目录保留）
↓
待重构原因写进标签，不写进文件名
↓
自动存第二份到外接盘（没插照样归档，标「还差一份」）
↓
DJI Studio 重构，导出结果按另存一份放回（原片不动，可撤回）
↓
精选复制到 icloud-selected
```

`DJI Reframe` 不是剪映里的功能，也不是日常必须打开的软件。它是 DJI 给 Adobe Premiere / DaVinci Resolve 使用的官方全景重构插件；本系统的默认路线仍然是先用 DJI Studio 导出可剪 MP4 / 截图，再进剪映。只有你明确要在 Premiere 或 DaVinci 时间线上继续调 360 视角时，才把 DJI Reframe 插件纳入流程。

### DJI 命名规则

```text
起跑瞬间_DJI360_reframe_9x16.mp4
冲线抬头_DJI360_reframe_慢放.mp4
操场全景_DJI360_flat360_master.mp4
奖牌特写_DJI360_snapshot_Wink已修.jpg
```

### DJI 原始文件规则

```text
原片统一归档，名字按「日期_地点_事件_画面_序号」
同组文件不拆散，归档后仍可批量改名、改回原名或撤回（scripts/media_ops/archive_rename.py）
如果在访达里改过名，系统可按大小和指纹重新认出
待重构原因另存标签，不写进文件名
不要直接把原始全景文件拖进剪映或导入 iCloud 照片
```

归档目录示例：

```text
素材归档/2026/20260515_青禾体育场_第8届青禾田径赛/
└── 20260515_青禾体育场_第8届青禾田径赛_起跑全景_01/
    ├── 20260515_青禾体育场_第8届青禾田径赛_起跑全景_01.OSV
    ├── 20260515_青禾体育场_第8届青禾田径赛_起跑全景_01.LRF
    └── batch-note.md
```

---


## 十二、Insta360 全景视频整理标准

Insta360 的原始文件必须成组保存。

Insta360 官方说明，桌面工作流适合处理全分辨率素材；通过 USB 或读卡器连接后会看到包括 INSV、LRV 在内的完整文件结构，而这些文件组应尽量保持在一起。([Insta360][3])

### Insta360 标准流程

```text
Insta360 相机 / SD 卡
↓
Mac 整卡复制
↓
inbox/YYYYMMDD_事件名_待整理
↓
项目/raw-vault/Insta360_原始全景_待重构/
↓
保持 .insv / .lrv / 元数据文件同目录
↓
Insta360 Studio
↓
预览、拼接、关键帧、重构视角
↓
导出 9:16 / 16:9 / snapshot
↓
输出到 项目根/work-cache/insta360-exports
↓
确认可用后回填项目 L3 根部
↓
精选复制到 icloud-selected
↓
项目文件夹由阿里云盘单向远程镜像
```

### Insta360 命名规则

```text
检录背影_Insta360_reframe_9x16.mp4
跑道跟拍_Insta360_reframe_16x9.mp4
冲刺瞬间_Insta360_reframe_慢放.mp4
观众欢呼_Insta360_snapshot_Wink已修.jpg
```

### Insta360 原始文件规则

```text
.insv、.lrv、同名文件组和元数据一起归档，不拆散
原片统一按「日期_地点_事件_画面_序号」归档，待重构原因另存标签
归档后要改名或改回原名，整组一起改；外接盘没插就等插上再改
重构导出后的视频另存一份放回，原片不动，换上后能撤回
```

---


## 十三、L3 项目可用素材原则

L3 是剪辑师和人工复核真正工作的地方，但它不是最终精选区。L3 内容目录不能由脚本模板硬编码出来，必须来自项目级全局分析：先看全项目素材、关键帧、Raw 关联组、项目叙事，再决定目录如何分。

```text
项目 L3 源文件
= 位于 项目根/某个 L3 内容目录/文件名.后缀 的项目正式素材
= 这个素材在项目语境里的事实原件或工作源
≠ 80 精选副本
≠ 90 jianying文件
≠ 91 成片输出
≠ ai-analysis 分析缓存
≠ additions 里的未归档素材

L3 根部 = 项目可用素材区
= 可直接查看、剪辑或进入下一步处理
≠ 最终精选
≠ 一定可发布
≠ 一定可进 iCloud 照片

raw-pending = 场景级待处理区
= 已知道属于哪个场景，但还需要修复、防抖、转码、补齐或人工确认
```

示例，仅表示“目录由项目语义决定”，不是固定模板：

```text
素材归档/2026/20260515_青禾体育场_第8届青禾田径赛/
├── 20260515_青禾体育场_第8届青禾田径赛_400米弯道推进_01.mp4
├── 20260515_青禾体育场_第8届青禾田径赛_起跑准备_01.mp4   （标签：待防抖）
├── 20260515_青禾体育场_第8届青禾田径赛_红墙团队领奖合影_01.jpg   （标签：未修）
└── batch-note.md
```

作品里引用的是副本；不用时可以把作品副本「移走」，归档原片还在，随时能放回来（`scripts/intake/work_copies.py`）。是否进入 iCloud 照片，经过 `icloud-selected` 判断。

例子：

```text
归档原片：
素材归档/2026/20260515_青禾体育场_第8届青禾田径赛/20260515_青禾体育场_第8届青禾田径赛_红墙团队领奖合影_01.jpg
标签：未修

修好另存：
素材归档/2026/20260515_青禾体育场_第8届青禾田径赛/20260515_青禾体育场_第8届青禾田径赛_红墙团队领奖合影_01_已修.jpg

80 精选副本：
项目根/icloud-selected/memorial/20260515_青禾体育场_第8届青禾田径赛_红墙团队领奖合影_01_已修.jpg

资产库索引：
library/memorial/青禾田径赛领奖合影.asset.md
```

`raw-vault` 和 `raw-pending` 只用来区分技术处理需求；所有待处理原因都另存标签，不再拼进文件名。

### 待处理判别与标签规则

待处理素材必须写明可复核原因，**原因和状态另存标签与说明，不写进文件名**（见 `scripts/media_ops/rename_media_file.py`）。

常见标签：

```text
未修
待修复
待修
待防抖
待截取
待降噪
待转码
待重构
太暗
模糊待选
缺日期
缺地点
缺画面
```

示例：

```text
20260515_广州白云机场_步行自拍_01.mp4   （标签：待截取）
20260515_兰州中川机场_大厅行走_01.mp4   （标签：待防抖）
20260515_榆中高铁站_广场阴天空镜_01.mp4   （标签：模糊待选）
```

“低清”只能在技术指标支持时使用：

```text
视频短边 < 720px = 可写低清 / 低分辨率
视频短边 >= 720px = 不得写低清
```

不要使用 `_低质`、`_画质差`、`_随便待选` 这类含糊标签。

`scripts/media_ops/validate_media_decisions.py` 会检查这些规则；一键脚本会在抽帧前先生成 `ai-analysis/media-decision-warnings.md`，有 ERROR 时停止后续分析。

---


## 十四、命名规则

原片和 L3 素材统一用 `日期_地点_事件_画面_序号`，原片归档到 `素材归档/<年份>/<日期>_<地点>_<事件>/`。日期用八位拍摄日期，状态另存标签。已有旧名照常读，人改过的名字以人的为准。

- 地点写人在哪（城市、校区、车站、场馆、街区），写到能确认的最细一级。拿不准写空，不猜。截图按来源写「手机截图」或「电脑截图」。
  - 人工确认的地点优先，其次用定位，再用看图结果。同一趟行程的前后照片只供人工核对，不自动抄用。
  - 默认保留看图给出的地点，依据留空也保留。只有依据提到包装、餐具、衣服、票据、屏幕等物品，又没有现场依据时，才清空地点。店名有没有抄全不影响判断。
  - 讲台、景石、外墙招牌等可以作现场依据。「不是门头」「没有拍到招牌」和印在餐盒上的招牌都不算。
  - 同一趟行程共用一个地点和事件，中途一顿饭不单独起主题。
- 事件单独写。正式活动用全名并带可确认的年份或届次，其他写做了什么，例如「修电动车坐垫」。不用「日常、资料留存、随拍、记录、打卡、留档」作事件。
- 日期、地点、事件或画面缺失时，保留已确认内容，缺项留空并另打标签请人补。
- 画面用2到8字写谁或什么在做什么，不重复地点和事件。同一画面沿用同一个词，序号接着编。比赛写号码布加动作，最多12字，号码只抄看得清的，例如「A23冲线」。

本节是命名规则的准绳，其他工作流、提示词和项目生成的提示词与本节一致。内容由人工或模型依据证据判读，程序清理名称、分配序号、保护关联组并检查冲突。

### 命名三层

```text
项目名
= 时间 + 主题 + 叙事对象
= 2026-lzu-400m-pov

L3 内容目录
= 剪辑/复核功能
= participants
= race
= post-race

文件名
= 日期 + 地点 + 事件 + 画面 + 序号
= 20260515_青禾体育场_第8届青禾田径赛_A23候场_01.MOV
= 20260515_青禾体育场_第8届青禾田径赛_A23冲线_01.HEIC
= 20260515_青禾体育场_第8届青禾田径赛_A23冲线_01.MOV
```

### 素材命名与作品风格分层

作品风格是某一次剪辑或输出的表达方向，不等于素材文件名本身。

```text
作品风格
= 第一视角全景跑400米
= 400米比赛记录
= 全景相机幕后 / 不便捷性表达
= 校运会人物状态短片

素材文件名
= 赛前全景相机调试_号码布02_LIVE01
= 起点举手示意_号码布02_近景
= 比赛全程_看台视角
```

统一口径：

```text
L3 原素材命名
= 日期 + 地点 + 事件 + 画面 + 序号
画面词写画面事实和素材特质

summary / project_overview / 资产卡片
= 画面事实 + 隐含叙事意图 + 可表达观点 + 适配作品风格

draft-project
= 某次剪辑的作品风格、叙事方案、使用素材记录

output
= 最终成片，可以按作品风格命名
```

例如同一条 `赛前全景相机调试_号码布02_LIVE01`，可以同时服务：

```text
第一视角全景跑400米
400米比赛记录
全景相机幕后 / 不便捷性表达
校运会人物状态短片
```

因此不要把 L3 源文件命名为：

```text
第一视角全景跑400米_赛前全景相机调试_号码布02_LIVE01
```

正确做法是：

```text
归档原片（实况照片同组同名）：
20260515_青禾体育场_第8届青禾田径赛_赛前全景相机调试_01.HEIC
20260515_青禾体育场_第8届青禾田径赛_赛前全景相机调试_01.MOV

summary / 资产卡片：
适配作品风格：第一视角全景跑400米、400米比赛记录、全景相机幕后感

draft-project：
第一视角全景跑400米_剪辑方案.md

output：
第一视角全景跑400米_竖屏版_Final.mp4
400米比赛记录_横屏完整版_Final.mp4
```

只有当素材本身已经是风格化衍生物，才允许把风格写进文件名：

```text
比赛全程_360重构_第一视角.mp4
比赛全程_360重构_小行星视角.mp4
起跑冲刺_竖屏高燃剪辑版.mp4
赛前全景相机调试_封面候选_Wink已修.jpg
```

判断优先级：

```text
1. 当前画面事实
2. 稳定素材特质：人物、动作、设备、视角、处理状态
3. 项目事件上下文
4. 可适配的作品风格
```

也就是：**素材命名用“特质到特质”，作品组织用“风格到风格”。**

内容分析必须分三层：

```text
画面事实
= 画面里能看见的主体、动作、设备、空间和状态

隐含叙事意图
= 这个画面在创作者叙事中想表达的价值，例如设备不便捷、拍摄成本、创作幕后、人物分心、真实尴尬、反差或失败感

可表达观点
= 这段素材能支撑的内容观点，例如“第一视角内容看起来爽，但拍摄准备很麻烦”
```

原则：

```text
1. 项目名已经说明的时间、地点、主题，不在每个文件名里重复
2. L3 目录已经说明的内容功能，不在每个文件名里重复
3. 文件名只写画面可见或可靠确认的信息
4. 如果项目包含人物画面，L3 结构必须有“人物呈现”或等价目录
5. 人物类文件名优先写人物状态、动作和识别线索，例如 号码布02、站位候场、看台候场
6. 动作过程类文件名优先写动作链条，例如 走向起点、起跑区赛前走动、起点举手示意、比赛全程
7. 结果记录类文件名优先写结果对象，例如 成绩表、赛后选手交流
8. 跨项目复用、交付成品、离开项目目录的副本，才需要在文件名或标题中补项目名
9. 同框 / 互动 / 交流 / 关系 只能在两个以上明确主体同时入画且存在关系线索时使用；单人主体不得因为背景有人就写同框
10. 视觉相似、同一主体、同一机位、同一场景、同一动作链条的短片段，默认归入同一个 L3 内容目录；除非画面证据能证明功能不同
11. 文件名的画面段写可见事实，不直接写观点判断；隐含叙事意图写进 summary、项目总览、资产卡片或剪辑备注
12. 看到相机、全景相机、胸前固定设备、控制器、脚架、收音、箱包等创作工具时，必须判断是否存在“创作幕后 / 设备负担 / 拍摄准备成本”的叙事价值，不能简单归为普通候场、普通自拍或普通空镜
13. 作品风格不直接驱动 L3 源文件名；同一素材可适配多个作品风格，风格写进 summary、资产卡片、draft-project 和 output
14. 只有风格化衍生物、发布成片、剪辑工程、封面候选或对外交付副本，才允许在文件名中写 `第一视角`、`小行星视角`、`竖屏高燃剪辑版`、`Final` 等风格 / 版本信息
```

### 剪辑内容类型命名

LLM / 人工做命名时，先判断素材属于哪种剪辑内容功能，再套用相应口径：

| 内容功能 | L3 目录口径 | 文件名口径 |
| --- | --- | --- |
| 人物呈现 | 人物状态、表情、候场、号码布、明确同框关系 | `看台候场远景_号码布02`、`赛前候场举手示意_号码布02` |
| 创作幕后与设备准备 | 相机、全景相机、胸前固定设备、控制器、脚架、收音、箱包、调试、安装、检查 | `赛前全景相机调试_号码布02`、`胸前设备检查_号码布02` |
| 动作过程 | 起跑、推进、冲刺、操作、运动过程 | `赛前走向起点_号码布02`、`起跑区赛前走动_号码布02`、`起点举手示意_号码布02_看台视角` |
| 环境交代 | 地点、空间、路线、场馆氛围 | `榆中校区操场看台环境`、`中川机场抵达通道` |
| 结果记录 | 成绩、奖牌、证书、赛后确认 | `成绩表_LIVE01`、`赛后选手交流_LIVE01` |
| 情绪互动 | 合照、拥抱、击掌、同学互动 | `20260515_青禾体育场_第8届青禾田径赛_同学合照_01`（标签：未修） |
| 可复用通用素材 | 原片留「素材归档」，资产库只登记卡片 | 文件名按统一格式起，资产卡片补项目名和用途 |
| Raw 重构源素材 | 按原始关联组同目录归档，不拆散 | `20260515_青禾体育场_第8届青禾田径赛_赛前候场_01.OSV/LRF`（标签：待重构） |
| 待修复/待确认 | 原片留归档，原因另存标签 | `20260515_青禾体育场_第8届青禾田径赛_看台候场_01`（标签：待防抖）、`20260515_青禾体育场_第8届青禾田径赛_人物近景_02`（标签：模糊待选） |

### Prompt 工作流

每次运行 `generate_ai_prompt.py` 后，项目内会生成：

```text
ai-analysis/prompts/workflows/
├── l3-structure-prompt.md
├── file-rename-prompt.md
├── clip-content-prompts.md
├── batch-rename-plan-prompt.md
└── icloud-asset-delivery-prompt.md
```

同时生成：

```text
ai-analysis/visual-similarity-groups.md
= 关键帧视觉相似候选组，只用于复核和提示 LLM，不作为删除或精选依据
```

这些 prompt 的职责：

```text
01_l3_structure_prompt
= 先做项目级 L3 内容目录结构

02_file_rename_prompt
= 对单个素材给出文件名，画面段写可见事实，叙事价值和适配作品风格写进 reason / narrative_value / compatible_work_styles

03_clip_content_prompts
= 按人物呈现 / 创作幕后与设备准备 / 动作过程 / 环境交代 / 结果记录 / 复用 / Raw 等剪辑功能判读，并区分素材功能与作品风格

04_batch_rename_plan_prompt
= 对一批泛名素材生成批量重命名计划；批量命名同样不把单一作品风格塞进 L3 源文件名

05_icloud_asset_delivery_prompt
= 判断 80 入库、资产库登记、交付发放和 91 输出命名；输出层可以使用作品风格，归档原片名按统一格式排（归档后要改名走 `scripts/media_ops/archive_rename.py`）
```

### 正确命名

```text
20260515_青禾体育场_第8届青禾田径赛_A23冲线_01.mov
20260515_青禾体育场_第8届青禾田径赛_A23冲线_02.mov
20260516_松桥修车店_修电动车坐垫_师傅拧螺丝_01.jpg
20260517_手机截图_核对报名结果_报名页显示成功_01.png
```

衍生物和交付副本可以标明处理方式、画幅或交付版本，例如 `冲线抬头_reframe_9x16.mp4`。

### 错误命名

```text
20260515_青禾体育场_第8届青禾田径赛_青禾体育场起跑_竖版_最终版_001.mp4
第一视角全景跑400米_赛前全景相机调试_号码布02_LIVE01.HEIC
IMG_8831.MP4
GX010281.MP4
VID_20260515_123456_final_final2.mp4
修复图最新版.jpg
真的最终版.mp4
冲线抬头_LIVE03.HEIC + IMG_8891.MOV + 修复信息.XMP
```

### 状态标签与已修后缀

待处理状态不再拼进文件名，统一另存标签：

```text
未修 / 待修复 / 待修 / 待防抖 / 待截取 / 待降噪 / 待转码 / 待重构 / 太暗 / 模糊待选 / 缺日期 / 缺地点 / 缺事件 / 缺画面
```

只有修好放回来的新文件，才会另存一份并用 `_已修` 后缀（重名再加两位编号），原片不动，换上后能撤回（`scripts/media_ops/processing_history.py`）。成片输出可用 `_发布版`、`_封面候选` 等版本标示。

### 地点精细化命名

按第十四节的顺序确认地点。定位信息包括手机或相机写入的 GPS 或 QuickTime location 元数据。

例如拍摄「考察站内换乘」时，确认站名可写 `20260518_松桥站_考察站内换乘_列车进站_01.mp4`。只能确认城市时，地点写到城市。设备来源明确的截图使用相应的截图地点词。
---
