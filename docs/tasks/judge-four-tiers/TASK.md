<!-- drive-task-kind: full -->

## 背景

用户 2026-12-31 把判片从三档改成四档，并要求「一个是在stage下面实际可用的快速迭代的demo 另一个是随着这个demo迭代的用html写好的规范 用于大模型判断的」。规范第 4 版已放在 `scripts/prompt-templates/judge-rulebook/rules.json`，`render.py` 生成给人看的网页。现在 AI 判片读的还是另一份说明书（`photo-judge/v1.3.md`、`video-segment-judge/v1.md`），两份会越走越远。

用户原话，和现有程序相反的地方：
- 「整组都不合格 肯定删除啊」：现在整组不合格全留「可能有用」（`scripts/intake/photos_triage.py:715-727`、`:1010-1033`）。
- 「删除的还有就是重复过多明显不到的」：现在同动作没选上的只降档（`:754-764`、`:1092-1098`）。
- 「看怎么通过后期没办法救回来（P图，亮图、aigc）闭眼 表情差 构图差等」：现在表情差、构图差不算毛病。
- 「其中满足一个就行」（六条占一条就是完美）：现在「特别好」限在一成。
- 「我如果觉得很赞的可以直接算好 就是一个初步的label；然后之前在icould的某些相册上也算数」。
- 「位置信息都没事」：地点名可以给看图的 AI。

## 不要动

- 不真跑任何看图模型，不打开真素材目录、照片库和外接盘；用假命令和合成图。不推送。
- 整理台的三档（`scripts/intake/footage_tiers.py` 的常量和行为）不改；四档只在判片和手机收发这条线上，往整理台写时按裁定 3 换算。
- `scripts/intake/photo_judgment.py` 只改读四档的换算，不改别的。
- 仓库公开：不写本机绝对路径、真实照片名、人名。
- 旧说明书 v1.1、v1.3、视频 v1 保留可用，旧批次和旧成绩照常能读。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| 四档和规范驱动 | `scripts/prompt-templates/judge-rulebook/render.py`、`scripts/prompt-templates/judge-rulebook/rules.json`、`scripts/intake/photos_viewing.py`、`scripts/intake/photos_triage.py`、`scripts/intake/video_triage.py`、`scripts/intake/phone_pack.py`、`scripts/intake/phone_sync.py`、`scripts/intake/photo_judge_eval.py`、`scripts/intake/photo_judgment.py`、`scripts/README.md`、`tests/test_photos_viewing.py`、`tests/test_photos_triage.py`、`tests/test_video_triage.py`、`tests/test_photo_judge_eval.py`、`tests/test_phone_pack.py`、`tests/test_phone_sync.py`、`tests/test_photo_judgment.py` | 说明书加载和输出校验、`resolve_similarity_group`、`apply_opinions`、手机收发换算、成绩换算 | 照取舍裁定 1～8 做，按裁定分几次本地提交 | `~/.photo-content-os/evidence/photo-judge-ruler/four.sh` | 裁定每条都有先红后绿的用例；旧版说明书和旧批次的现有用例仍过；因用户口径改变而改断言的，在汇报里逐条列出 |

- 目标层：medium
- 汇报开头先列关键改动位置：文件、行号范围、改了什么、哪里风险高；没改代码就写明。
- 固定验收：已有实现要复用；不复用就点名那个实现，写明输入、输出、副作用哪里不同；内部链路不留没有调用方的兼容分支。

## 业务信息三问

- 以哪份为准：规矩以 `scripts/prompt-templates/judge-rulebook/rules.json` 为准；网页和给 AI 的说明书都由它生成，不手写第二份
- 谁能改：规矩由总控按用户原话改 `rules.json`；AI 的档只由判片程序写；用户的档只由收回改判写
- 人改过再重跑还在吗：在。重判只改 AI 的档，用户的档不动；补一条测试

不碰业务信息时，整节只写一行：不涉及：<理由>

## 查重记录

- 新增依赖：无
- 新增公共函数：无

不需要：只改已有函数内部，`build_prompt` 放在已有的 render.py 里

## 规则卡短表

| 触发场景 | 必须做到 | 会失败的反例 | 检查命令 |
| --- | --- | --- | --- |
| BE-11 读配置、凭据或外部数据出错时 | 区分确实缺失、不可读、降级、处理中和未知；读取成功且为空才报缺失，保留真实原因，只有用户能修的情况才给相应入口 | 违反 BE-11 | 见上方验证命令 |
| OPS-05 写 shell 脚本 | 删除式同步先取回核对独有产物，失败传退出码停远端执行。｜ tee 开 pipefail 或直写文件。set -e 下 git ad… | 违反 OPS-05 | 见上方验证命令 |

## 取舍裁定

1. **一份规范**：`scripts/prompt-templates/judge-rulebook/render.py` 增加 `build_prompt(kind)`，从 `rules.json` 生成照片和视频两份给 AI 的说明书正文：四档定义、去处、适用规矩（带编号），加上现有说明书里的输出格式和安全要求（只读、不联网、不写身份）。`rules.json` 里 `edition` 就是版本号，照片记 `r4`、视频记 `r4`。生成的说明书内容摘要写进批次；规矩一改，摘要就变，旧批次不受影响。网页和说明书里每条规矩的编号和文字必须一致，写测试守住。
2. **AI 输出**：`tier` 取 完美／不错／冷处理／删除；加 `rule`（用到的主要规矩编号，必须在规范里存在）；加 `fix`（待修要做什么，没有写「无」）；完美必须写明六条里占了哪条（`hit`）。`flaw` 取值加「表情差」「构图差」「跑焦」「什么都体现不了」。只有「删除」才允许 `flaw` 不是「无」，但能修的写 `fix` 不判删除。去掉「一般不超过一成」和按比例截断。
3. **取值换算**：收发手机用 `good`＝完美、`fine`＝不错、`cold`＝冷处理、`cut`＝删除；`keep` 只用于旧批次。往整理台写：完美→特别好，不错和冷处理→可能有用（四档原值另存），删除→建议删。
4. **相似组**：先按动作分开，动作不同的各判各的。同一动作有合格的：留最好的一张（先挑都睁眼的），其余判删除，规矩写「删3」，指向留下的那张。同一动作全都不合格（闭眼、没拍到人或有硬伤，而且 AI 都说拿得准）：全部判删除，规矩写「删4」，不指向任何一张。AI 拿不准的不参与，放冷处理并标「拿不准」。单张不成组的按自己的毛病判。删除仍然只是建议，程序不动原片。
5. **先验标签**：条目带 `favorite` 为真的，AI 判得低于完美时改成完美并记来源「你收藏过」；带 `madeAlbum` 为真的至少不错。只读传进来的字段，不去打开照片库。用户改判永远优先。
6. **地点**：条目有地点名时写进给 AI 的清单，字段 `place`；没有就空着。只用地点名，不给经纬度。
7. **对照成绩**：`photo_judge_eval.py` 支持四档对照；旧的三档人工答案换算成「特别好→完美、建议删→删除、可能有用→不错或冷处理都算对」，在成绩里单独报有几张是这样换算的。新旧两版能比较，启用门槛的意思不变。
8. **默认版本不切换**：新说明书先能用、能考，启用仍走现有的比较和启用命令。

## 固定规则

- 工作区主人是派你的会话 aa778d41-4b63-46b5-9635-d987eaca4f19，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。
- 提交说明末尾带 `Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>`。测试在开发机跑，长任务用 `rbox wait` 前台等。
