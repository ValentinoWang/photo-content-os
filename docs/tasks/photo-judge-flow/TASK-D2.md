<!-- drive-task-kind: unit -->

## 背景

策划台这边已经能收两个可选字段：每张照片的画面短语 `picture`（1 到 30 字），每批的来源 `sourceKind`（`icloud_photos` 或 `local_folder`）。手机页靠来源决定说「放进相册」还是「已记录」。本单让制作台把它们发过去。电脑端命令行的能力列表里有 `desk_photo_source_v1` 才认得这两个字段，没有就不能发，发了整包会被拒。

已定取舍：

1. 打包（`phone_pack.build_pack`）把判图时的 `picture` 放进每张照片，把这一批的来源放进批次。没有短语的照片不写这个字段，不写空串。短语走和理由一样的安全清洗，洗完为空就不写。
2. `reasonText` 只放理由，不拼短语。
3. 本地记录里的摘要按带新字段的包算；没有新字段的包，摘要和今天逐字节相同。算法和策划台一致：两个字段只在有值时才进摘要。
4. 能力探测只用现有的 `_probe_cli_capabilities`。电脑端没有 `desk_photo_source_v1` 时，在 `phone_port.send_photo_batch` 真正发出去的那一刻转成旧包：去掉两个字段；有短语时理由写成「短语。理由」，超过 60 字就只留理由。本地记录和回执里的摘要仍是原包的，不跟着变。
5. 升级前没发完的那一批（本地记着旧摘要）要能接着发：重新打包后的摘要对不上时，把新字段去掉再算一次，和旧摘要相同就按旧包继续，不报 `pending_digest_mismatch`；还对不上照旧报错。
6. 不改判图、分档、写相册和收回改判的逻辑。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| D2 | `scripts/intake/phone_pack.py`<br>`scripts/intake/phone_port.py`<br>`scripts/intake/phone_transfer.py`<br>`tests/test_phone_pack.py`<br>`tests/test_phone_transfer.py`<br>`tests/test_phone_replay.py`<br>`tests/fixtures/desk-phone.json` | `phone_pack.py` 484 行摘要、960–1050 行装包；`phone_port.py` 88–102 行字段表、430–560 行校验、1092 行发送；`phone_transfer.py` 536–600 行续发 | 按「已定取舍」逐条做，每条先写会红的断言再改绿 | `/Users/vsiyo/.photo-content-os/evidence/desk-photo-source/d2-check.sh` | 退出码 0；旧包摘要与改前相同 |

- 范围补充（总控授权）：`PHOTOS_CAPABILITY` 所在的常量文件可以加一个新能力名；同一条发送链路上不改就做不成的文件直接改，不用停下来问，在汇报里列出来和理由。
- 必须有的测试：有能力时两个字段原样发出；没能力时发的是旧包、理由按第 4 条拼；拼完超 60 字只留理由；短语带本机路径或人名相册名被清掉；第 5 条的续发；策划台算出的固定摘要（空包 `7fe668d2463ebbbaa06eb637de073159deb4d04e3c3b0d98e158463a0c091e1b`，标题「旧」、时间都为空）这边也算得出。
- 接口样例以策划台为准：`/Volumes/PDWork/worktrees/planning-desk-desk-photo-source/apps/media/web/contracts/desk-phone.json`，只读，照它更新本仓库的 `tests/fixtures/desk-phone.json`。
- 不真调模型，不读真素材目录，不碰照片库，不真发照片。
- 目标层：medium
- 汇报开头先列关键改动位置：文件、行号范围、改了什么、哪里风险高。
- 固定验收：已有实现要复用；不复用就点名那个实现，写明输入、输出、副作用哪里不同；内部链路不留没有调用方的兼容分支。

## 业务信息三问

- 以哪份为准：判图结果里的 `picture` 和批次的来源。
- 谁能改：判图和用户在整理台的改名；发送这一层只读。
- 人改过再重跑还在吗：在，发送不回写判图结果。

## 查重记录

- 新增依赖：无
- 新增公共函数：无

记录：不需要：只改已有函数内部

## 固定规则

- 工作区主人是派你的会话 03b33065-b818-4006-baa9-4b7c8b058299，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。
- 本单不提交、不推送。

## 规则卡短表

| 触发场景 | 必须做到 | 会失败的反例 | 检查命令 |
| --- | --- | --- | --- |
| BE-11 读外部数据出错时 | 区分确实缺失、不可读和未知；读取成功且为空才报缺失 | 能力读不出来就当成「有新能力」去发 | 见上方验证命令 |
| TEST-04 造测试数据 | 按真实形状造数，成功、失败、空各至少一例 | 只测有短语的照片 | 见上方验证命令 |
