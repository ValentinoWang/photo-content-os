# iCloud 照片入库与手机同步

> **现行口径（2026-12-25 台北时间对齐代码）**：相关说明见 [术语与目录层级](terminology-and-layout.md) · [术语清单](terminology-manifest.json) · [项目目录与素材处理](project-materials.md) · [平台职责与云端边界](platform-and-cloud-boundaries.md) · [自动化与检查清单](automation-checklist.md) · [素材高频情形决策表](decision-tables/frequent-decisions.md)。

## 八、iCloud 照片执行规则

iCloud 照片只保存 iCloudReady 内容。

Apple 官方说明 iCloud 照片会让照片和视频在设备间保持最新；关闭 iCloud 照片后，新的上传、编辑、删除不再同步到该设备。这个机制决定了：只要拍摄设备自动同步未筛选素材，iCloud 照片就会重新变成杂乱素材池。([苹果支持][8])

因此执行标准是：

```text
iCloud 照片 = 精选展示库
iCloud 云盘 = 文档同步 / 按需中转 / 归档副本
阿里云盘 = 远程镜像库
```

iCloudReady 的含义固定为：已整理、已修复或已确认无需修复、已去重、可长期回看、可导入 iCloud 照片的内容。

重要边界：`icloud-selected` 是精选展示入口，不是归档入口。原片统一放进 `素材归档/<年份>/<日期>_<地点>_<事件>/`，名字按「日期_地点_事件_画面_序号」，状态另存标签。自动存第二份已经接上：第二份存在外接盘上（两份别放同一块盘），没插也照样归档并标「还差一份」，插上后自己存并逐个读回比对指纹，放不下会写还差多少。iCloud 占位文件不收（`scripts/intake/archive_batch.py`、`scripts/media_ops/scan_media_manifest.py`）。

### 可以进入 iCloud 照片的内容

```text
1. Wink 修复后的照片
2. Wink 增强后的视频
3. 已重构的 DJI / Insta 全景视频
4. 已整理的 Live Photo 原始组
5. 已选关键帧的 Live Photo
6. 封面候选图
7. 发布成片
8. 高光回看短片
9. 值得长期回看的合照、自拍、奖牌图、身份图
```

### 不允许进入 iCloud 照片的内容

```text
1. 未筛选照片
2. 未修复照片
3. 废片
4. Raw 文件
5. Log 文件
6. DJI 原始全景文件
7. Insta360 .insv / .lrv 原始文件
8. jianying文件
9. 转码缓存
10. 临时测试输出
11. 拆散或命名不一致的 Live Photo 半组
12. 用 Wink 修复 JPG + 原 MOV 假冒的原生 Live Photo
```

### 入库路径

每个项目只允许从这个文件夹导入 iCloud 照片：

```text
icloud-selected
```

`icloud-selected` 必须继续分下一级目录，不能把所有精选平铺在 80 根部：

```text
icloud-selected/
├── project-selected
├── cover-candidates
├── memorial
├── phone-reusable
├── live-photo-groups
├── final-output
└── pending-review
```

各目录含义固定：

| 目录 | 放什么 | 导入 iPhone / iCloud 照片后的相册建议 |
| --- | --- | --- |
| `project-selected` | 这个项目最值得回看的代表照片、视频、情绪瞬间 | `项目_YYYYMM_项目名精选` |
| `cover-candidates` | 可做小红书、抖音、视频封面或图文首图的图片 | `素材库_封面候选` |
| `memorial` | 超脱项目本身的人生节点、身份节点、重要关系、重要成果 | `纪念_主题名` |
| `phone-reusable` | 未来经常会在手机端调用的空镜、人物状态、口播垫片、通用图 | `素材库_校园空镜常用` / `素材库_人物状态常用` |
| `live-photo-groups` | 准备回导照片 App 的 HEIC / MOV / XMP 同名 Live Photo 组 | `项目_YYYYMM_LivePhoto精选` |
| `final-output` | Final 成片、发布版、高光回看短片 | `项目_YYYYMM_发布成片` |
| `pending-review` | 暂时不确定归类、待确认是否值得进 iCloud 照片的内容 | 不直接导入，确认后移动到 01-06 |

执行路径：

```text
项目 L3 源文件
↓
挑选长期值得保存的内容
↓
复制到 icloud-selected/对应子目录
↓
检查是否已修复 / 已重构 / 已去重 / 可展示
↓
导入 Mac 照片 App
↓
加入对应 iCloud 照片相册
```

### 入库后源素材怎么办

导入 iCloud 照片后，80 只是长期回看的精选副本。归档原片和清理分两类处理：

| 内容 | 存放与第二份 | 什么时候能清 |
| --- | --- | --- |
| 80 精选副本 | 导入 iCloud 照片 | 照片 App 已有展示副本，可按需清理作品里的精选副本 |
| 作品里的副本 | 引用自「素材归档」 | 发布满一个月只提醒清作品副本（`scripts/intake/work_copies.py`），移走后归档原片还在，随时能放回 |
| 归档原片与原始组 | 电脑 `素材归档/<年份>/<日期>_<地点>_<事件>/` + 外接盘自动存第二份（两份别放同一块盘；没插标「还差一份」） | 不随发布满一个月自动清理；只有另两块独立盘核对且两个不同剪辑软件通过重开演练，才移进 30 天可恢复删除区（`scripts/intake/archive_eviction.py`） |
| 修好的成图/视频 | 另存一份（后缀 `_已修`），原片不动，换上可撤回 | 与原片同组保留（`scripts/media_ops/processing_history.py`） |
| 检索信息 | 归档清单、归档说明与索引 | 长期保留 |

以后找旧素材时，不从 80 反推全量项目；先搜归档索引卡，再按索引卡里的阿里云盘路径或移动硬盘路径恢复。

### Live Photo 入库规则

Apple 官方说明，Live Photo 使用「导出未修改的原片」时会导出为一个静态图文件和一个视频文件；如果勾选 “Export IPTC as XMP”，还会导出保存 IPTC 信息的 XMP 边车文件。照片 App 也支持通过「文件 → 导入」把外部存储里的照片和视频重新导入图库。([苹果支持][9])([苹果支持][10])

因此 Live Photo 进入 `icloud-selected` 时必须按原始组处理：

```text
同一个 Live Photo 的 HEIC / MOV / XMP 必须同名不同后缀
必须放在同一个文件夹
必须一次性一起导入照片 App
导入后检查是否恢复为 Live Photo
```

正确：

```text
冲线抬头_LIVE03.HEIC
冲线抬头_LIVE03.MOV
冲线抬头_LIVE03.XMP
```

错误：

```text
冲线抬头_LIVE03.HEIC
IMG_8891.MOV
修复信息.XMP
```

XMP 的作用是保留标题、关键词、说明、部分 IPTC 元数据等辅助信息；它不是决定 Live Photo 能否恢复的唯一关键。Live Photo 能否重新合成，核心仍然是静态图和 MOV 视频内部关联信息保持一致；技术讨论里常提到图片和视频里的 `ContentIdentifier` 需要匹配。([Apple Support Community][11])

执行结论：

```text
HEIC + MOV = Live Photo 主体
XMP = 元数据辅助文件
同名 = 管理和重新导入时最稳
同文件夹 + 一次性导入 = 恢复 Live Photo 的关键动作
```

相册命名：

```text
202605_兰大校运会_精选
202605_兰大校运会_封面候选
202605_兰大校运会_合照
202605_兰大校运会_发布成片
```

---

## 九、手机照片进制作台脚本

以下说明从 `scripts/README.md` 移入本页（`scripts/README.md` 保持与 Obsidian 同步协议一致）。

- `intake/photos_album_pull.py`：配合独立 PhotoKit 小程序 `intake/photos_album/PhotosAlbumExport.app`，通过 `build`、`status`、`pull` 从指定 iCloud 照片相册（默认「进制作台」）拉取未取过的原片与已修版本进 `inbox/手机相册_YYYY-MM-DD/`；实况照片成对落地、保留磁盘余量底线并用 `.desk-state/photos-album-pull.json` 幂等防重，文件名带照片标识的 8 位摘要，同盘优先硬链接后删源，exFAT 在锁内改名，遇到同名文件只接受 SHA-256 一致的内容，中断后按清单续跑。支持`/Volumes/<盘名>` 挂载点与卷设备号复核（拔盘报 `disk_disconnected`，不退回写本机）以及按张数 180s/张、上限 2 小时超时。小程序还支持 `preview`（长边 1080 小图、返回 `isScreenshot` 与所属相册可见性，读不到标题/成员按安全收缩处理；支持 `--exclude-ids-file` 先跳过已看过的照片且不占名额不导小图，读不了报错，显式返回 `truncated` 与 `already_seen_count`，因磁盘空间不足中途停下时 `truncated` 为真）和 `album-add`（只收带 `modificationDate` 的名单，白名单仅「特别好」「建议删」，写入前复查子集、写后回读唯一相册成员集合核对，不删除、不修改照片）。
- `intake/photos_triage.py`：面向手机照片库的粗糙整理与标注流水线，支持 `scan`（1080 像素图判断并记录判断尺寸、最终定档统一守卫 `<800px` 禁模糊、实况须本地像素全黑或重复、视频只看封面不因封面暗/糊判删、截屏不进任何一趟且默认可能有用/不给模型看、按白名单标 `modelAllowed`，复用 `plan_inbox_batches` 切段后按开始时间往后并成约 60 张一趟，尾趟不足 20 张并回前一趟、原已 ≥60 张不拆、无拍摄时间并进最后一趟，`tripId` 只由成员决定；未取完时先留出合并前最后一小段再合并；复用 `footage_tiers.suggest_tiers` 本机分档；有相似组事实 `eyes`/`action`/`sure` 时经纯函数 `resolve_similarity_group` 决定留哪张——动作不同全留，同动作优先都睁眼再按档位/分数/实况/清晰度排，只有闭眼也留且最高到「可能有用」，`看不清`/`没有人`不当闭眼，`sure`为假不让位，无模型意见时行为不变；存 `.desk-state/photos-triage/<批次>/` 且权限 0700）、`record`（要求顶层 `batchId`+32 位十六进制 `submissionId` 与每行显式 `modificationDate`，历史提交幂等/冲突校验、改档须带最新 `basedOn`，每次提交经临时文件同步后改名为 `decisions/<六位序号>-<submissionId>.json`，按序回放，损坏即停）、`report`（逐张 `viewed` 与整批 `batch` 分开统计同意/改档/救回）、`apply --confirm [--trip <tripId>]`（多趟必须指定 `--trip`、跨批次锁覆盖查空到回读，小程序独占「建议删」写入锁直到退出，超过截止时间停止写入，`cutExpectedCount` 只在回读核对通过后给出数量，没有目标时为 `null`，失败时省略）和 `clean`（严格按 `^preview_[0-9]+\.jpg(\.part)?$` 校验并只删小图，保留判断记录）；不主动调用外部模型。
- `intake/photos_viewing.py`：显式入口 `view --batch <批次>`，只取 `modelAllowed` 为真且非截屏的预览图，转 sRGB、长边 1024、重编码去除全部拍摄信息，仅带编号进 `0700` 临时目录（编号映射留本机批次目录 `viewing/`）；固定调用 Antigravity 4 号与常量模型 `gemini-helium-high`（不换号/模型/厂家）。代理查找先读环境变量 `DESK_AGENT_PROXY`（绝对路径），未设置时从 `PATH` 查找 `agent-proxy`，都没有或 `AGENT_PROXY=off`/已有 `https_proxy`/`HTTPS_PROXY` 时跳过。按时间顺序分份（每份最多 60 张，相似组/连拍不拆开，单组超 60 单独成份，尾份不足 15 张并进前份；第二段、第三段超 60 张同理按组分份），每份各自混入 3 张随机颜色形状假图（5 色：红/蓝/绿/黄/紫；颜色与形状正确词同时出现即通过，「方」仅认方形/方块/正方/矩形/长方）、相似组轮混入 1 组 3 张合成脸（睁眼/闭眼/睁眼且抬手），各自新编号打乱并独立算时限。假图没看对、条数/格式不对或超时换新编号新假图重看一次，额度满/没登录/串号立刻停；每份看完原子写入 `viewing/progress.json`（v2，旧版本当作无进度从头看，损坏照旧报错）以便下次接着看；假图没看对时写入 `0600` 的 `viewing/last-failure.json`（只含假图预期与 AI 所说，绝不含真照片信息），停下消息写明已看完份数；任一未通过均清理临时目录（启动时也会清掉上次遗留目录）。
- `intake/phone_desk.py`：制作台手机版一条命令入口，默认只打印一句不含路径、批次编号、错误栈、相册名的中文，`--json` 输出详情；同一时间只许一个在跑，断了再跑从断点续接：
  - `run [--since 日期] [--dry-run] [--now]`：取小图 → 看图 → 并意见（复用已有小图与 `viewing/opinions.json` 重算 `batch.json`，不重导照片库）→ 逐趟打包（默认标题按日期范围写成「12 月 15 日」「12 月 15 日到 21 日」或「11 月 29 日到 12 月 4 日」）→ 逐趟发送；截屏不进任何一趟、不发到手机、记成看过，收尾有截屏时说明「另有 N 张截屏没放进来」（0 张不说）；非断点续跑且未取完为假时，若新非截屏照片不到 30 张且离上次发出不到 7 天，则不看图、不推进度、删掉本次小图目录，返回退出码 0 并提示「才 N 张新照片，先攒着」（从没发过或加 `--now` 不攒）；`--since` 省略时从上次成功截止往前看 30 天但不早于首次起点 `firstSince`（首次取最近 7 天，旧进度文件缺失时用已有批次最早 `since` 补，用户显式传入更早 `--since` 时起点往前移；没取完时从游标续取不再多退）；已发过及看过但没发（不给看、截屏、被跳过的趟）的照片通过 `0600` 临时列表传给小程序先跳过（用完即删，不进日志），旧小程序不认识参数或未返回 `truncated` 时报 `helper_outdated` 提示重新编译；小程序自己报 `truncated` 时留出合并前最后一小段给下一轮（只有一小段时照常处理并推进到最后一张时间），单次命令最多自动跑 6 轮，进度不动则停下报错；`--dry-run` 走到打包为止不发；排除相册读 `.desk-state/phone-desk/settings.json` 的 `excludeAlbums`（文件在但读不了就停下）；看图失败停在看图不发给手机。
  - `sync`：调用现有 `phone_sync.sync_once` 拉取手机确认决定并执行同步。
  - 电脑端能力预检：`run`（非 `--dry-run`）在扫描和看图之前、`sync` 在拉取决定之前、`connect` 在发起连接之前复用 `DeskPort` 的 `--version --json` 读取与缓存检查 `desk_photos_v1`；缺能力或不认 `--studio` 时报「电脑端版本旧了，升级后再发照片」并停下（不看图、不推进度、不算发过、退出码非零），版本读不到单独报读不到，能力已过但策划台网站不支持照片接口时单独报「策划台还没更新到能收照片的版本」；`--dry-run` 不受影响。
  - `status`：只读查看上次跑到哪、等你看几趟、等执行几趟、卡在哪。

### 第一次连接

1. **配对这台电脑**：打开制作台设置，填入策划台给的配对码，完成电脑配对。
2. **发起制作台连接**：在终端运行 `.venv/bin/python scripts/intake/phone_desk.py connect`。第一次跑会打印一个网址和六位核对码（三位一组），并在确认前退出码为 3。也可以加 `--agent-dir <目录>` 直接指定配对代理目录，不读配对记录。
3. **在手机上点允许**：用手机打开打印出来的网址，核对六位核对码一致后点「允许」。回到电脑再运行一次同一条 `connect` 命令，看到「已连接」和到期日期（台北时间）就完成了。

遇到提示时按提示办：说「先在制作台设置里填配对码」就是还没配对；说「先运行 phone_desk.py connect」就是制作台还没连接或已过期；说「配对记录读不了」说明本机配对文件损坏或不可读，先停下来排查；说「电脑端版本旧了，升级后再发照片」说明电脑端还没更新到支持制作台连接的版本。
