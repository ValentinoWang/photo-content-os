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

重要边界：`icloud-selected` 是精选展示入口，不是归档入口。原片统一放进 `素材归档/<年份>/<日期>_<地点或活动>/`，名字按「日期_地点或活动_画面_序号」，状态另存标签。自动存第二份已经接上：第二份存在外接盘上（两份别放同一块盘），没插也照样归档并标「还差一份」，插上后自己存并逐个读回比对指纹，放不下会写还差多少。iCloud 占位文件不收（`scripts/intake/archive_batch.py`、`scripts/media_ops/scan_media_manifest.py`）。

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
| 归档原片与原始组 | 电脑 `素材归档/<年份>/<日期>_<地点或活动>/` + 外接盘自动存第二份（两份别放同一块盘；没插标「还差一份」） | 不随发布满一个月自动清理；只有另两块独立盘核对且两个不同剪辑软件通过重开演练，才移进 30 天可恢复删除区（`scripts/intake/archive_eviction.py`） |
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
