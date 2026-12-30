# 素材文字传到策划台：制作台这一半怎么做的

拍的视频太大，也不该离开电脑。制作台先在本机把视频看成一段段文字，给每段画面行截一张小图，看图和转写齐备后默认自动传到策划台；策划台写稿并交接回来时，分镜直接预选选好的那段画面，点链接可回本机打开原片停在那几秒。

策划台那一半写在策划台仓库的同类技术文档里。两边共同的约定是命令行输入输出、出片交接里的 `ownFootage` 和回看链接，改任何一处都要两边一起改。

## 1. 数据怎么走

```text
原片 ──看图、转写──▶ 素材索引（起止、画面说明、景别、最清楚时刻、说话内容）
                         │ scripts/intake/trip_text_board.py：列表汇总、撤回、补传操作入口
                         │ scripts/intake/trip_text_jobs.py：每 60 秒看索引，每 10 分钟查管理员开关
                         │ scripts/intake/trip_text_defaults.py：传前读五项默认（离线用本账号缓存）
                         ▼
        scripts/intake/trip_text.py（合并跳过词、算待传行）+ trip_text_thumb.py（画面行截 480×360 小图）
                         │ scripts/intake/trip_text_send.py：先记账、按趟加锁、整趟发送与对账
                         │ mediapilot footage send（标准输入一整趟 JSON）
                         ▼
                      策划台（写稿默认用上本人素材，出片交接带 ownFootage）
                         │
        ┌────────────────┴────────────────┐
        ▼                                 ▼
studio/script_tables/storyboard.py   /?clip=<指纹>&from=<起>&to=<止>
按指纹预选策划台定好的那几秒          scripts/intake/trip_text_open.py 弹窗停在那几秒
```

## 2. 什么会传、跳过词与小图怎么截

| 会传 | 不传 |
|---|---|
| 通过筛选的行：起止毫秒、正文、景别、最清楚时刻 | 原视频、声音、本地文件名、目录、盘符、拍摄地点 |
| 画面行可选的 480×360 JPEG 小图（≤61,440 字节，单趟 ≤100 张） | 说话行小图、照片 EXIF/GPS 元数据、标了私密的视频、照片 |
| 视频显示名、时长、横竖、人物、趟名、趟号 | 命中跳过词的行、未勾选（手勾模式）的行 |

- **跳过词取并集**：本地 `scripts/intake/trip_text_terms.json`（孩子、长相、地点词与模式）与策划台管理员 `skipWords` 归一化后取并集，命中即跳过该行及附图，不改本地词表；趟名、片名或人物命中时改中性名或清空人物。显示名去掉后缀、日期、编号和目录，最多 30 字，全去掉写「第 N 条」。
- **小图怎么截**（`scripts/intake/trip_text_thumb.py`）：仅当管理员 `withThumb` 为开且是画面行时截。优先用看图给的 `bestMs`，没给或越界取段中点，在段内做片尾防越界回退（绝不越出 `[startMs, endMs]`）；按方向转正后居中裁 4:3 缩到 480×360，清元数据，按质量档（85、72、60、48、35）压到 ≤61,440 字节并解码复核。源片不存在报 `source_missing`，无权限或读盘出错另报 `source_unreadable`。先保全部文字，超 100 张或超整趟 8 MiB 只省图不截字；截不到或压不下也只省图，文字照传。

## 3. 自动传、新旧边界、补传与手勾趟

- **传前先读默认**（`scripts/intake/trip_text_defaults.py`）：启动与每次发送前调 `mediapilot footage defaults --json` 读五项默认，按服务地址和账号隔离缓存在状态目录。断网、超时、限流时沿用本账号上次有效缓存；从未读到过、缓存损坏、换号或身份不明时不猜测、暂不自动传，明确拒绝或未登录照常拦截。
- **自动传怎么触发**（`scripts/intake/trip_text_jobs.py`）：服务启动时拉起后台巡检（退出时停止），每 60 秒看一眼素材索引是否变化，每 10 分钟重读一次管理员开关（不管索引变没变）；索引未变且无到期重试时不调命令行。一趟里每条可见视频都看过图且转完字（含明确无声 `no_voice`）才入队，转字失败停下写原因；一次只传一趟，断网或限流按退避时间重试，重启接着做。
- **「以前的」怎么圈**：首次读到 `autoSend` 为开，或由关变开那一刻，在收新素材前立刻把索引里已有的全部趟号和原片指纹写入状态目录的 `legacy-boundary.json`；关闭期新增、旧片改名或重建索引都算「以前的」，不自动传。名单丢失或读坏立即暂停自动传，防把旧素材全传上去。
- **补传**：本人点「把以前的也传上去」（`trip_text.backfill`，由 `scripts/intake/trip_text_board.py` 接入口调 `trip_text_jobs.backfill`）才把当前未传、未撤回、未在传的旧趟固定成一批，走同一套筛选、截图、发送流程；重复点击合并进同一批，不打开 `autoSend`，也不改新旧边界。
- **补进来的新视频再传一次**：自动传过的趟（`selectionMode` 为 `auto`）若归档目录里补进新视频，待新片看完图、转完字后对比已传指纹与已尝试记录，自动整趟再传一次；只改了字不自动重传。
- **本人自己勾着传的趟不自动传**：已有旧状态文件且 `selectionMode` 为 `manual`（或无字段的历史手勾文件）的趟，后台不自动重传，也不擅自扩大范围；补传时仍只发本人勾选且摘要未失效的行，本人改过的字照旧保留并标 `human`。

## 4. 编号与剪开、修过的片怎么对上

编号全由内容算，本机不存对照表，算法和策划台逐字一致：

| 编号 | 怎么算 | 用来做什么 |
|---|---|---|
| 原片指纹 | 整个文件的 sha256，64 位 | 找回原片；改名、挪目录不变，改内容才变 |
| 行号 `rowId` | `sha256("{原片指纹}:{起毫秒}:{止毫秒}:{类别}")` 前 32 位 | 认出同一段，重传不重复 |
| 内容指纹 `digest` | 画面行 `{bestMs, shot, text}`、说话行 `{text}` 排序后 sha256 前 32 位 | 判字有没有变；看图重跑或助手改字掉勾，人改不掉 |
| 趟号 `tripId` | 归档目录 sha256 前 16 位 | 整趟替换、整趟撤回，不泄露目录名 |

修过或切出来的小段指纹会变，传时把原片指纹写进 `derivedFrom`，策划台自动让旧版退出；回看时若原片已切段，按切段记录换算到对应小段，跨切点连着放，切掉的跳过。

## 5. 命令行、发送、看已传内容与撤回

命令行约定（`mediapilot` 0.5.0 起，能力标记 `footage_text_v1` 与 `footage_defaults_v1` 分开判断）：

| 命令 | 时限 | 成功时 `data` |
|---|---|---|
| `mediapilot --version --json` | 10 秒 | 顶层 `{name, version, capabilities}`，无外壳 |
| `mediapilot whoami --json` | 10 秒 | 当前空间与账号身份，用来隔离缓存和回执 |
| `mediapilot footage defaults --json` | 10 秒 | 五项默认：`autoSend`、`withThumb`、`autoPick`、`creatorsMayEdit`、`skipWords` |
| `mediapilot footage list --json` | 10 秒 | `{items: […]}`，核对连通与已传清单 |
| `mediapilot footage send --json --input -` | 110 秒 | `{state: "done", receipt: {tripId, result, revision, clipCount, lineCount, retiredClips, arrivedRetired, receivedAt}}` |
| `mediapilot footage show <趟号> --json` | 20 秒（对账 8 秒） | 策划台这一趟现在的全部内容；已撤回时 `state` 为 `withdrawn` |
| `mediapilot footage withdraw <趟号> --json` | 60 秒 | `alreadyWithdrawn` 真假都算撤掉 |

- **发送与对账**（`scripts/intake/trip_text_send.py`）：按趟加锁，同一趟同一内容整包摘要未变直接跳过（幂等）。发前先在本机记 `sending`，成功落 `sent` 清 `sending`；超时或结果不明先用 `footage show`（8 秒）对账，查清为止不盲目重发，仍不明回 `send_unsure` 留待下次核对（60 秒冷却）。新增错误码须登记 `studio/script_sheet/constants.py` 的 `FOOTAGE_*_CODES`，漏了会按退出码猜成未连接。
- **看已传内容**：素材列表（`trip_text.list`，由 `scripts/intake/trip_text_board.py` 汇总）只读本机任务与回执摘要（停在哪一步、为什么、传了几条几段几张图、何时传的，以及该趟第一条有画面视频的帧地址 `frame`，没有则为 `null`，不读视频文件），首屏不轮询策划台。点开一趟走 `trip_text.sent_detail`（`scripts/intake/trip_text_send.py`）调 `footage show` 取策划台真实收到的那一版，本机后来改的字不冒充已传；本机还有原片时按段补本地帧预览地址，离线、未登录、返回损坏、明确不存在或已撤回分开提示。
- **单行放行与立即发送**（`trip_text.keep`、`trip_text.deliver`，均在 `scripts/intake/trip_text_board.py`，仅允许浏览器调用）：
  - `trip_text.keep`（`{tripId, rowId, digest, on}`）经 `trip_text.keep_row` 把带提醒的行写入或移出 `state["keeps"]`，行摘要变化回 `409 row_changed`；后续自动重传或补传都会按 `keeps` 放行，不会冲掉。
  - `trip_text.deliver`（`{tripId}`）直接走 `trip_text_send.deliver_trip(..., origin="manual")` 按管理员默认（含小图、跳过词与 `keeps`）发送并幂等去重；允许重传已撤回的趟（发送前清 `withdrawnByUser`，若明确发送失败则恢复为已撤回、不落假状态），手勾趟（`manual`）保持只传勾选行，已在传或撤回中回 `409 desk_refused`。
- **撤回**（`trip_text.withdraw`，入口在 `scripts/intake/trip_text_board.py`，先调 `trip_text_send.withdraw_trip` 再调 `trip_text_jobs.note_trip_withdrawn`）：文字和小图一起撤，本机原片不动；原片不在本机也能撤。撤回前落标记并取消待发或重试，成功或明确已撤后移除回执、记 `withdrawnByUser`，重启、自动传和补传都不再重发。

## 6. 回看原片与分镜带上策划台选的画面

- **从策划台点回来**：链接 `<制作台地址>/?clip=<64位小写指纹>&from=<起毫秒>&to=<止毫秒>`，含起不含止。只有传给过策划台且未撤回的才打得开，停在起点、播到终点停，只弹一次。错误码：`clip_not_sent` 404、`version_not_found` 404、`drive_offline` 409、`index_unreadable` 503。画面地址带 `&ms=` 按 100 ms 取整，指定版本不在不悄悄换新版。
- **分镜怎么带上策划台选的画面**（`studio/script_tables/storyboard.py`）：策划台出片交接给已确认的镜带上 `ownFootage: {fingerprint, startMs, endMs, title}`。制作台读分镜时现算（不复制素材、不写覆盖文件）：按指纹匹配本机素材索引里的片和版本，预选那几秒给分镜表和剪辑方案用，标记来源为 `desk`；本人换过或清掉的镜以本人为准，重新交接也不会冲掉；本机找不到那条片报「策划台选的那段，这台电脑上没找到」，字段无效或超片长报「策划台选的那段读不懂」，均不拦出片。

## 7. 本机存了什么

全放在状态目录下，权限 0600，先写临时文件再替换，带文件锁，读坏报错不冒充空状态：

- `trip-text` 目录每趟一份 `<趟号>.json`：趟名、人物、选法（`selectionMode`）、手勾与摘要、最近回执（`sent`）、在途标记（`sending`）、重试时间与 `withdrawnByUser`。
- `trip-text-defaults` 目录：按服务与账号隔离缓存的五项默认和最近活跃身份。
- `trip-text-jobs` 目录：`legacy-boundary.json`（新旧边界）与 `jobs-state.json`（补传批次、暂停原因、每趟进度与已尝试指纹）。

## 8. 代码和测试在哪

| 管什么 | 代码 | 测试 |
|---|---|---|
| 排趟、筛选、合并跳过词、改字 | `scripts/intake/trip_text.py`、`scripts/intake/trip_text_terms.json` | `tests/test_trip_text.py`、`tests/test_trip_text_selection.py` |
| 截段内 480×360 小图 | `scripts/intake/trip_text_thumb.py` | `tests/test_trip_text_thumb.py` |
| 传前读默认与按账号缓存 | `scripts/intake/trip_text_defaults.py` | `tests/test_trip_text_defaults.py` |
| 自动传、新旧边界、补传、补片重传 | `scripts/intake/trip_text_jobs.py`、`studio/server.py` | `tests/test_trip_text_jobs.py` |
| 传、撤回底层、对账、看已传内容 | `scripts/intake/trip_text_send.py` | `tests/test_trip_text_send.py`、`tests/test_trip_text_delivery.py`、`tests/test_trip_text_history.py` |
| 列表汇总与 `list`/`withdraw`/`backfill`/`keep`/`deliver` 入口 | `scripts/intake/trip_text_board.py`、`studio/routes/footage.py` | `tests/test_trip_text.py`、`tests/test_trip_text_history.py`、`tests/test_trip_text_jobs.py`、`tests/test_trip_text_send.py`、`tests/test_trip_text_delivery.py` |
| 调命令行、超时与错误归类 | `studio/script_sheet/desk_port.py`、`studio/script_sheet/constants.py` | `tests/test_planning_desk_port.py` |
| 点回来找那一段、取任意帧 | `scripts/intake/trip_text_open.py`、`scripts/intake/inbox_frame.py` | `tests/test_trip_text_open.py`、`tests/test_inbox_frame.py` |
| 分镜预选策划台 `ownFootage` | `studio/script_tables/storyboard.py` | `tests/test_storyboard_table.py` |
| 看图字段与页面 | `scripts/media_ops/footage_models.py`、`studio/static/pages/library-text.js`、`studio/static/ui/clipview.js` | `tests/test_footage_models.py`、`tests/test_library_text_page_ui.py`、`tests/test_clipview_ui.py` |

依赖方向：单向四层 `trip_text.py` → `trip_text_send.py` → `trip_text_jobs.py` → `trip_text_board.py`（底层不向上引用，即 `trip_text.py` 不引用 send、jobs、board，`trip_text_send.py` 不引用 jobs、board，`trip_text_jobs.py` 不引用 board），反过来成环会被 `tests/test_import_direction.py` 与推送检查拦住。

## 9. 踩过的坑

- **两边各用假的对方测，全过，接起来是错的。** 改约定时拿真实输出原文给对方读一遍，防回执少包层或漏错误码。
- **「没传完」和「不知道」不能混，先记账再调命令。** 先落 `sending` 再发，超时用 `footage show` 对账，防重复上传或账实不符。
- **一份坏文件连累全部、边界文件丢了绝不能放行。** 翻多趟找片时坏一份先记下继续找；但 `legacy-boundary.json` 丢了或坏了必须立刻暂停自动传，防把历史素材全传上去。
- **源片缺和读不到要分开报。** 截小图时只有文件真不存在才报 `source_missing`，没权限或盘读错另报 `source_unreadable`，不把硬盘故障当成删片。
