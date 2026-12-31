# 平台职责与云端边界

> **现行口径（2026-12-25 台北时间对齐代码）**：相关说明见 [术语与目录层级](terminology-and-layout.md) · [术语清单](terminology-manifest.json) · [项目目录与素材处理](project-materials.md) · [iCloud 照片入库](icloud-photos.md) · [自动化与检查清单](automation-checklist.md) · [素材高频情形决策表](decision-tables/frequent-decisions.md)。

## 二、各平台职责边界

| 平台 / 工具                      | 定位            | 执行规则                                                                                                                                                          |
| ---------------------------- | ------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **MacBook**                  | 活动整理中枢与主归档 | 原片统一归档到 `素材归档/<年份>/<日期>_<地点>_<事件>/`，文件名按「日期_地点_事件_画面_序号」排，状态另存标签。素材和归档在同一块盘上时走克隆，几乎不多占地方。发布满一个月只提醒清作品副本，归档原片不自动删。 |
| **98_Agent任务队列**          | 文档任务队列        | 位于 Obsidian / iCloud vault，负责云端和 Mac 之间的任务说明、brief、YAML task 和结果文档沉淀；它告诉 Mac “要做什么”，不承载真实素材执行状态。 |
| **openclaw-queue**           | 本地素材执行控制队列 | 位于 Mac 本地素材根，负责 JSON 控制文件、本地批次绑定、执行状态和结果位置；它告诉 Mac 本地素材系统“从哪个批次开始、怎么执行、结果放哪里”。 |
| **剪映 Mac 版**                | 人工精剪活动工具      | 真实草稿优先留在本机 SSD，由人创建和编辑；项目 `draft-project/edit-handoff/{project_revision}` 保存当前版本的剪辑交接物，旧 native import pack 仅保留为历史证据。                                                                                   |
| **HyperFrames**              | AI 动态包装素材生产器  | 负责标题卡、信息卡、图文动画、口播增强和可复用组件；进入剪映的是导出的 MP4/PNG，不是 HyperFrames 源工程。                                                                                         |
| **iCloud 云盘**                | 按需中转盘         | 不承载全量素材库；只在需要跨设备、临时传输或人工导入 iCloud 照片时使用，不能作为项目源文件、Raw、缓存和分析资产的唯一位置。                                                                                                           |
| **Syncthing / iCloud 文档同步** | 文档任务层同步器 | 只承载 Obsidian vault 里的 `98_Agent任务队列` 等轻量任务说明和结果摘要；不直接同步 Mac 本机 `openclaw-queue`，不把 `inbox`、项目 L3、原始照片、视频、Live Photo 组或剪映缓存作为同步对象。 |
| **iCloud 照片**                | 精选展示库         | 只保存整理过、修复过、值得长期回看的内容；Live Photo 只接收已整理的同名原始组或精选衍生图，不保存未筛选素材、Raw、废片、全景原始文件、临时文件。                                                                                                             |
| **Wink Mac 版**               | 修复与增强工具       | 统一负责照片修复、视频增强、人像修复、画质增强、防抖、降噪、调色等。Wink 在 App Store 标注支持 iPhone、iPad、Mac，并提供视频与照片增强、4K upscaling、防抖、降噪、AI Color 等功能。([App Store][1])                           |
| **DJI Studio / DJI Reframe 插件** | DJI 全景重构工具    | 日常默认用 DJI Studio 把 DJI 原始全景素材重构成 9:16、16:9、截图或 master 文件，再进入剪映。DJI Reframe 是给 Adobe Premiere 或 DaVinci Resolve 使用的官方全景重构插件，不是剪映流程的必经步骤；只有需要在 Premiere / DaVinci 里继续调视角时才用。DJI 官方下载中心列有 DJI Studio、DJI Reframe - Plugin for Adobe Premiere 和 DJI Reframe - Plugin for DaVinci Resolve。([DJI Official][2]) |
| **Insta360 Studio**          | Insta 全景重构工具  | Insta 原始 .insv / .lrv / 元数据文件成组保留，先用 Insta360 Studio 重构后再剪。Insta360 官方说明，桌面端通过 USB 或读卡器传输最稳定，并且 INSV、LRV、元数据应作为一组保留。([Insta360][3])                           |
| **阿里云盘**                     | 远程镜像备份盘       | 每个整理后的项目文件夹单向上传到阿里云盘；不在阿里云盘端改名、移动、删除、剪辑。阿里云盘官网显示其支持 Mac 客户端并可开启本地自动同步；阿里云文档也说明同步备份可支持双向同步或单向上传。([阿里云盘][4])                                                    |
| **外接盘**                     | 自动第二份备份       | 自动存第二份已经接上（`scripts/intake/archive_replica.py`、`studio/settings/second_copy.py`）。两份别放在同一个地方；归档时外接盘没插也照样归档到电脑并标「还差一份」，插上后自己存并逐个读回来比对指纹，放不下会写还差多少。 |

---


## 三、本地与云端关系

你的系统里 Mac 本地是真相，云端只是不同出口，它们职责完全不同。

```text
Mac 本地素材根
= 全量素材、项目结构、工程、输出、AI 分析资产的唯一工作真相

iCloud 云盘
= 按需中转盘
= Mac / iPad / iPhone 文件 App 可访问
= 不承载全量素材库，不放 Raw、缓存和未筛选项目全量素材

iCloud 照片
= 精选展示库
= 只放整理后的照片、视频、Live Photo 原始组 / 关键帧和成片
= 不承担项目素材库职责

阿里云盘
= 远程镜像备份盘
= 只接收整理后的项目文件夹
= 不参与日常剪辑，不作为文件真相

Syncthing / iCloud 文档同步
= 同步 Obsidian vault 里的 98_Agent任务队列
= Mac Agent 再桥接到本机 openclaw-queue
= 不同步 inbox 原素材
```

Apple 官方说明 iCloud Drive 可以在 Mac 上开启 “Sync this Mac”，并可在 Finder 里查看 iCloud Drive 文件夹；同时 Apple 也提醒，第三方云服务管理同类文件夹可能干扰 iCloud Drive 的更新。因此阿里云盘在这套系统中只做**单向远程镜像**，不做第二个工作同步盘。([苹果支持][5])

最终关系是：

```text
Mac 本地整理
↓
iCloud 照片：80 精选展示入库
↓
阿里云盘：整理后项目的远程镜像
↓
外接盘：自动存第二份（没插标「还差一份」，插上后自己存并读回比对指纹）
↓
发布满一个月只提醒清作品副本；电脑上的归档原片需另两块独立盘核对且两个不同剪辑软件通过重开演练后才移进 30 天可恢复删除区
```

---

## 四、发布后的素材生命周期与两类清理

发布后清理分两种，别写混：

1. **作品里的副本「移走」**（`scripts/intake/work_copies.py`）：移走前逐个重核副本和归档那份的指纹，且不在同一块盘上；移走后归档原片还在，随时能放回原位。**发布满一个月只提醒清作品副本**，不自动删原片。
2. **电脑上的归档原片清理**（`scripts/intake/archive_eviction.py`）：必须同时满足——除了电脑这份以外，另外两块不同的盘上都有新鲜核对过的独立副本，且两个不同的剪辑软件都通过了重新打开演练。满足后写出清单，把电脑这份移进 30 天可恢复删除区。

| 阶段 | 触发条件 | 电脑上状态 | 第二份 / 备份状态 | 入口与说明 |
| --- | --- | --- | --- | --- |
| 使用中 | 正在剪辑或刚出片 | 作品副本和归档都在电脑上 | 自动存第二份到外接盘；没插标「还差一份」 | `scripts/intake/archive_replica.py` |
| 发布后保留 | 发布满一个月 | 只提醒清作品副本；归档原片仍在 | 外接盘已存并读回比对指纹 | `scripts/intake/work_copies.py` |
| 已冷归档 | 另两块独立盘核对 + 两个剪辑软件重开演练 | 电脑上的归档原片移进 30 天可恢复删除区 | 两块独立盘保留核对过的副本 | `scripts/intake/archive_eviction.py` |
| 恢复期 | 要复剪旧作品 | 按原位置放回作品副本或从删除区/外接盘恢复 | 原归档不直接改动 | `scripts/intake/work_copies.py` |

说明：废片按三档处理（`scripts/intake/footage_tiers.py`），点一次确认才删；电脑素材文件夹里的进 30 天可恢复删除区，相机卡和外接盘上的不删原卡，只记可撤回的「不拷进来」。修好的放回来另存成一份（后缀 `_已修`），原片不动，换上后能撤回（`scripts/media_ops/processing_history.py`）。配置、索引或外接盘读不到时，一律如实报读不到或没插上。

---


## 五、阿里云盘远程镜像目录

阿里云盘云端建立一个完全对应的镜像根目录：

```text
📂 Creator_Media_RemoteMirror_阿里云盘
│
├── 📂 项目素材
│   └── 📂 2026-lzu-revisit
│       └── 📂 2026-lzu-travel-and-sports
│
├── 📂 library
│
├── 📂 deliveries
│
└── 📂 archive
```

阿里云盘不镜像这些目录和临时入口：

```text
inbox
项目根/work-cache
jianying-drafts
项目/additions
未完成临时转码文件
软件缓存
本地删除复核区
```

原因很简单：

```text
inbox = 未整理入口，里面可能有废片、重复素材、临时素材
项目根/work-cache = 项目级加工缓存区，里面是加工副本、临时输出、转码中间件
jianying-drafts = 本机活动剪映草稿区，不作为远程镜像源
项目/additions = 未合并增量入口，还没有进入正式项目素材判断
```

阿里云盘只接收整理后的内容：

```text
项目素材
library
deliveries
archive
```

---


## 六、阿里云盘同步模式

阿里云盘只使用：

```text
单向上传
Mac 本地素材根 → 阿里云盘
```

不使用：

```text
双向同步
阿里云盘 → Mac
阿里云盘端编辑
阿里云盘端删除
阿里云盘端重命名
```

阿里云文档对同步备份的说明里，双向同步会让本地与云端完全一致，一端变更同步到另一端；而单向上传更适合备份场景，云端目录变化不会影响本地文件。你的素材系统应该使用单向上传逻辑。([阿里云帮助中心][6])

### 阿里云盘同步任务

在 Mac 的阿里云盘客户端中建立这些任务：

```text
任务 1：
本地路径：
/Users/vsiyo/Desktop/照片筛选/projects/2026-lzu-revisit
云端路径：
Creator_Media_RemoteMirror_阿里云盘/项目素材/2026-lzu-revisit
模式：
单向上传

任务 2：
本地路径：
/Users/vsiyo/Desktop/照片筛选/library
云端路径：
Creator_Media_RemoteMirror_阿里云盘/library
模式：
单向上传

任务 3：
本地路径：
/Users/vsiyo/Desktop/照片筛选/deliveries
云端路径：
Creator_Media_RemoteMirror_阿里云盘/deliveries
模式：
单向上传

任务 4：
本地路径：
/Users/vsiyo/Desktop/照片筛选/archive
云端路径：
Creator_Media_RemoteMirror_阿里云盘/archive
模式：
单向上传
```

### 每个项目的同步记录

每个具体项目文件夹必须有：

```text
aliyun-sync-manifest.md
```

模板：

```markdown
# 阿里云盘远程镜像记录

项目名称：2026-lzu-travel-and-sports

## 本地工作路径

/Users/vsiyo/Desktop/照片筛选/projects/2026-lzu-revisit/2026-lzu-travel-and-sports

## 阿里云盘镜像路径

Creator_Media_RemoteMirror_阿里云盘/项目素材/2026-lzu-revisit/2026-lzu-travel-and-sports

## 同步模式

单向上传：Mac 本地素材根 → 阿里云盘

## 同步范围

- [x] L3 可用素材
- [x] RawVault 原始不可直用素材
- [x] Wink 修复结果
- [x] DJI Studio 输出
- [x] Insta360 Studio 输出
- [x] jianying说明
- [x] Final 成片
- [x] iCloud 照片精选入库文件夹

## 不同步范围

- [ ] inbox
- [ ] 项目根/work-cache
- [ ] 项目/additions
- [ ] 未完成临时转码文件
- [ ] 未合并的additions素材
- [ ] 软件缓存

## ai-analysis 同步规则

- [x] 默认同步 media-manifest.json、project-overview.md、summaries/、prompts/、*_plan.json
- [ ] keyframes/ 与 audio/ 是可重建分析缓存，可按空间情况排除

## 操作日志

- [2026-05-XX]：项目完成初步整理，进入 项目素材
- [2026-05-XX]：DJI / Insta 全景已完成重构输出
- [2026-05-XX]：Wink 修复结果已回填 L3
- [2026-05-XX]：Final 输出完成
- [2026-05-XX]：阿里云盘远程镜像检查完成
```

---


## 七、iCloud 云盘执行规则

iCloud 云盘是按需中转和文档同步层，不是项目素材工作区。只有临时跨设备传输、Obsidian 文档同步、归档副本或人工导入 iCloud 照片前的过桥文件可以放在这里。

Apple 的 Finder 可以显示 iCloud Drive 文件状态：只在 iCloud、等待上传、已下载、保持下载等；其中“Downloaded”表示文件在 Mac 和 iCloud 之间已经保持最新，“Keep Downloaded”表示即使空间紧张也保持下载。([苹果支持][7])

如果某个中转文件临时放在 iCloud 云盘，剪辑或处理前必须执行：

```text
项目文件夹右键
↓
保持下载 / Keep Downloaded
↓
确认 Finder 里没有等待上传、只在云端、空间不足状态
↓
再复制回 Mac 本地素材根，进入剪映 / DJI Studio / Insta360 Studio / Wink / HyperFrames
```

不允许：

```text
收进 iCloud 占位文件（扫描和归档遇到占位文件直接拒收，不读也不标完成，见 scripts/intake/archive_batch.py、scripts/media_ops/scan_media_manifest.py）
直接剪只在云端的占位文件
直接让 Wink 或 DJI / Insta 软件读取未下载文件
直接让阿里云盘同步未下载完整的占位文件
直接把剪映真实草稿放在 iCloud 云盘上编辑
```

---
