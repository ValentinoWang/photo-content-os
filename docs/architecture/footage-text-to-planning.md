# 素材文字传到策划台：制作台这一半怎么做的

拍的视频太大，也不该离开电脑。所以先在本机看成一段段文字，本人逐行勾过，才把勾了的字传给策划台。策划台写稿时知道你拍了什么；从稿子点回来，本机打开原片，停在那几秒。

策划台那一半写在它仓库的 `docs/development/footage-text.md`。两边的约定见第 5、7 节，改任何一处都要两边一起改。

## 1. 数据怎么走

```text
原片 ──看图、转写──▶ 素材索引（每段：起止、画面说明、景别、最清楚那一刻、说的话）
                         │ scripts/intake/trip_text.py：按一趟拍摄排好，读的时候现算编号
                         ▼
        素材库「传文字到策划台」：逐行勾、改字、起名、写画面里的人是谁
                         │ 右栏显示的就是会传出去的全部
                         ▼
        scripts/intake/trip_text_send.py：和右栏逐项比，一样才传
                         │ mediapilot footage send（标准输入一整趟 JSON）
                         ▼
                      策划台
                         │ 稿子里的一镜：用哪条、第几秒
                         ▼
        /?clip=<原片指纹>&from=<起>&to=<止> ──▶ scripts/intake/trip_text_open.py 找到那一段 ──▶ 弹窗停在那几秒
```

## 2. 什么会传，什么不传

| 会传 | 不传 |
|---|---|
| 勾了的行：起止时间、正文、景别、最清楚那一刻 | 画面、声音、缩略图 |
| 视频的显示名、时长、横竖、画面里的人（本人写的） | 文件名、目录、盘符、拍摄地点 |
| 这一趟的名字、趟号 | 没勾的行、标了「先别公开」的视频、照片 |

- 默认一行都不勾，也没有「全部勾上」。「整条勾上」会跳过提到孩子、写了长相、写了地点的行。提醒词在 `scripts/intake/trip_text_terms.json`，只提醒，不拦。
- 显示名默认从素材标题里去掉视频后缀、日期、相机编号、地点和目录名，最多 30 字；全去掉后为空就写「第 N 条」。
- 勾的是当时那句话。看图重跑、或助手改了字，这一行的勾自动掉；本人自己改的，勾留着。

## 3. 编号：按内容算，不用随机号

一开始想过给每段配一个 UUID（随机唯一编号）。没有用，因为随机号要两边各存一张对照表，表丢了就对不上，重传还会变成两份。现在的编号都由内容算出来：

| 编号 | 怎么算 | 用来做什么 |
|---|---|---|
| 原片指纹 | 整个文件的 sha256，64 位 | 找回原片。改名、挪目录都不变；内容动过就变 |
| 行号 `rowId` | `sha256("{原片指纹}:{起毫秒}:{止毫秒}:{类别}")` 前 32 位 | 认出同一段。哪台电脑算都一样，重传不会重复 |
| 内容指纹 `digest` | 正文、景别、最清楚那一刻排好键再 sha256，前 32 位；说话行只算正文 | 看字有没有变：变了勾要掉，或者显示「改过，还没重传」 |
| 趟号 `tripId` | 归档目录的 sha256 前 16 位 | 整趟替换、整趟撤回。策划台看不到目录名 |

原片在本机，编号能随时重算，所以本机不存对照表。算法和策划台逐字一致，用写死的样例核对，改一边必须改另一边。

## 4. 剪开的、修过的怎么对上

- **传的时候：** 修过的文件、从长视频切出来的小段，内容指纹都会变。这时在 `derivedFrom` 里写上原来那条的指纹，策划台就知道是同一段画面，不会让新旧两份同时给人挑。查不到原来那条就写 `null`，记一条警告。
- **点回来的时候：** 原片已经切成小段，就按切的时候记下的起止换算到小段上。跨切点给两段，连着放；切掉没留的那一截跳过；整段都没留，回「这一版的画面找不到了」。

## 5. 传和撤回

命令行约定（`mediapilot` 0.5.0 起，能力标记 `footage_text_v1`）：

| 命令 | 时限 | 成功时 `data` |
|---|---|---|
| `mediapilot --version --json` | 10 秒 | 顶层 `{name, version, capabilities}`，没有外壳 |
| `mediapilot footage list --json` | 10 秒 | `{items: […]}`，只用来看连得上连不上 |
| `mediapilot footage send --json --input -` | 110 秒 | `{state: "done", receipt: {tripId, result, revision, clipCount, lineCount, retiredClips, arrivedRetired, receivedAt}}` |
| `mediapilot footage show <趟号> --json` | 20 秒，对账时 8 秒 | 这一趟现在的全部内容；撤回了的 `state` 是 `withdrawn` |
| `mediapilot footage withdraw <趟号> --json` | 60 秒 | `alreadyWithdrawn` 真或假，都算撤掉了 |

传一次的步骤（`scripts/intake/trip_text_send.py`）：

1. 页面把右栏显示的内容交过来，服务端拿自己算的逐项比。有一处不同就回 `content_changed`，一个字都不传。
2. 先在本机记一笔 `sending`，再调命令。中途断电、超时，这一笔还在。
3. 有确定结果就清掉这一笔：成功记 `sent`，确定没成保留上一次的。
4. **超时不等于没传。** 当场先用 `footage show` 看一眼，内容一样就算成功（撤回也这样，看不到了就算撤掉）。还是不清楚就回 `send_unsure`，留着 `sending` 那一笔；下次打开这一趟时再用 `footage show`（8 秒时限）对一遍，本机记录以策划台的现状为准。没问到的话，60 秒内不重复问。
5. 整趟替换：每次都传完整的一趟，不传差别。再传一次不会重复。

错误怎么说给人听：

| 情况 | 错误码 | 说法 |
|---|---|---|
| 没装、版本太旧 | `desk_unsupported` 409 | 策划台还收不了，勾好的都在 |
| 没登录、配对解除 | `desk_unlinked` 409 | 还没连策划台，勾好的都在 |
| 连不上、太频繁 | `upstream_unavailable` 503 | 策划台连不上，勾好的都在，连上再传 |
| 对方拒收 | `desk_refused` 409 | 原样转述对方那句 |
| 确定没成 | `send_failed` 502 | 没传完，策划台里还是上一次的 |
| 不知道成没成 | `send_unsure` 502 | 不确定传完没有，再传一次不会重复 |

命令行多一个新错误码时，要登记进 `studio/script_sheet/constants.py` 的 `FOOTAGE_*_CODES`。漏了会按退出码猜：退出码 3 一律当成没连上。

## 6. 本机存了什么

`<制作台状态目录>/trip-text/<趟号>.json`，一趟一份，权限 600，先写临时文件再换名，带文件锁：起的名字、画面里的人、勾了哪几行（连当时的 `digest`）、上次传出去的（`sent`）、正在传的（`sending`）。

- 读坏了报 `trip_text_unreadable`，不当成「一行没勾」。
- 找某条视频时要翻所有的趟。一份坏了先记下、接着找；全都没有、中间又有坏的，才报读不到。
- 改的字写回素材索引，标明是人改的，重新看图、重新转写都不会盖掉。

## 7. 从策划台点回来

链接：`<制作台地址>/?clip=<原片指纹 64 位小写>&from=<起毫秒>&to=<止毫秒>`，含起不含止。三样缺一样就当普通打开。

- **只有传给过策划台、现在没撤回的才打得开。** 别的网站拼一个链接，弹不出没传过的私人画面。
- 打开时停在起点那一刻，不自动播。点播放放到终点停，再点就接着往下放。
- 只弹一次，关掉、后退、刷新都不再弹。

| 错误码 | 什么时候 |
|---|---|
| `clip_not_sent` 404 | 没传过、撤回了、不是这台电脑传的 |
| `version_not_found` 404 | 那一版的文件不在了 |
| `drive_offline` 409 | 文件在没插的盘上 |
| `index_unreadable` 503 | 素材索引读不到 |

画面地址带 `&ms=` 可以取任意一刻，按 100 毫秒取整。指定的那一版不在了就说找不到，不悄悄换成最新版。

## 8. 代码和测试在哪

| 管什么 | 代码 | 测试 |
|---|---|---|
| 排出一趟的文字、勾、改字、起名 | `scripts/intake/trip_text.py`、`scripts/intake/trip_text_terms.json` | `tests/test_trip_text.py` |
| 传、撤回、对账 | `scripts/intake/trip_text_send.py` | `tests/test_trip_text_send.py` |
| 调命令行、错误归类 | `studio/script_sheet/desk_port.py`、`studio/script_sheet/constants.py` | `tests/test_planning_desk_port.py` |
| 点回来找那一段 | `scripts/intake/trip_text_open.py` | `tests/test_trip_text_open.py` |
| 某一刻的画面 | `scripts/intake/inbox_frame.py` | `tests/test_inbox_frame.py` |
| 看图时多要景别、最清楚那一刻、有没有人 | `scripts/media_ops/footage_models.py`、`scripts/prompt-templates/file-rename-prompt.md` | `tests/test_footage_models.py` |
| 页面 | `studio/static/pages/library-text.js`、`studio/static/ui/clipview.js` | `tests/test_library_text_page_ui.py`、`tests/test_clipview_ui.py` |

依赖方向：`scripts/intake/trip_text.py` 只读本机，不引用 `scripts/intake/trip_text_send.py`；后者引用前者。反过来会成环，推送检查会拦。

定稿的界面：`docs/design-drafts/page-library--footage-text-to-planning--2026-12-26/`。需求卡：`Pho_R35`。

## 9. 踩过的坑

- **两边各用假的对方测，全过，接起来是错的。** 制作台用假命令测，命令行用假制作台测，两边都绿。拿真回答对着读才发现：回执少包一层，太旧时的错误码这边不认识。以后改约定，要拿对方真实吐出来的几份原文读一遍。
- **「没传完」和「不知道」不能混。** 超时当成失败，人会以为策划台里没有，其实已经收下了。
- **先调命令再记账会丢。** 进程中途没了，本机说没传，策划台说有。所以先记一笔再调。
- **一份坏文件连累全部。** 循环里碰到读不了的就抛，别的趟也打不开。

## 10. 现在到哪了

制作台这一半都在 `dev`。策划台发布 0.5.0 命令行以前，`trip_text.link` 回 `unsupported`，页面照常能勾、能改，传的按钮不能点。
