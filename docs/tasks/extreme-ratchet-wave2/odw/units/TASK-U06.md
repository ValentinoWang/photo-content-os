<!-- drive-task-kind: unit -->

## 背景

按 [03-收敛稿](/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/03-收敛稿.md) 和探针行号执行，起点 `f0209ef`。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| U06 | `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/studio/settings/model_provider_config.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/direct_video/generate.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/direct_video/film_templates.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/direct_video/openmotion_import.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/direct_video/promo_plan.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/direct_video/shot_recipes/upstream/shot-polish/build-compare.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/direct_video/shot_recipes/upstream/shot-polish/build-final.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/scripts/direct_video/shot_recipes/upstream/shot-polish/serve.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/studio/returned_candidate.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/studio/roughcut/drafts.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/studio/server.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/studio/video_workflow.py`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests/test_wave2_direct_studio_atomic.py`（新建） | 本单元命中清单 | 发布直出及回传流写，补 ASR 回退诊断并去除配置转发 | `/bin/bash -c 'unit_root=$(/usr/bin/git rev-parse --show-toplevel) && /Users/vsiyo/.local/share/task-scratch/xr24-wave2/w2t2/bin/rtest.sh "$unit_root" photo "$unit_root/tests/"{test_wave2_direct_studio_atomic.py,test_r276_direct_video.py,test_r276_direct_api.py,test_r276_direct_media.py,test_r226_funasr_words.py,test_film_templates.py,test_openmotion_import.py,test_pho_r05_promo_plan.py,test_model_provider_config.py,test_ps4_returned_candidate.py,test_p1a_installed_concat_return.py,test_concat_return.py,test_r226_drafts.py,test_r275_work_delete.py,test_video_workflow_atomic_receipts.py} -q && probe=$(/Users/vsiyo/.local/share/task-scratch/xr24-wave2/w2t2/bin/rprobe.sh "$unit_root" /tmp/photo-extreme-ratchet-wave2-U06.json studio/settings/model_provider_config.py scripts/direct_video/generate.py scripts/direct_video/film_templates.py scripts/direct_video/openmotion_import.py scripts/direct_video/promo_plan.py scripts/direct_video/shot_recipes/upstream/shot-polish/build-compare.py scripts/direct_video/shot_recipes/upstream/shot-polish/build-final.py scripts/direct_video/shot_recipes/upstream/shot-polish/serve.py studio/returned_candidate.py studio/roughcut/drafts.py studio/server.py studio/video_workflow.py tests/test_wave2_direct_studio_atomic.py) && printf "%s\n" "$probe" && /usr/bin/grep -Fxq "范围内命中 0" <<< "$probe"'` | 故障注入证明上传和下载不留下半成品，ASR 故障可区分且保持 proportional 行为，三个配方脚本仍可运行，20 处命中归零。 |

- 目标层：small / medium

## 命中清单

20 处。下列路径与单元表中的绝对路径对应，编号后是起点行号。

- `studio/settings/model_provider_config.py` · `ARCH-15` `506`
- `scripts/direct_video/generate.py` · `REL-21` `769`；`REL-23` `724`
- `scripts/direct_video/film_templates.py` · `REL-23` `144`、`184`
- `scripts/direct_video/openmotion_import.py` · `REL-23` `390`、`401`
- `scripts/direct_video/promo_plan.py` · `REL-23` `167`
- `scripts/direct_video/shot_recipes/upstream/shot-polish/build-compare.py` · `REL-23` `83`
- `scripts/direct_video/shot_recipes/upstream/shot-polish/build-final.py` · `REL-23` `61`
- `scripts/direct_video/shot_recipes/upstream/shot-polish/serve.py` · `REL-23` `53`
- `studio/returned_candidate.py` · `REL-23` `50`、`97`、`135`
- `studio/roughcut/drafts.py` · `REL-23` `386`
- `studio/server.py` · `REL-23` `1152`
- `studio/video_workflow.py` · `REL-23` `305`、`314`、`346`、`602`

## 实施要求

- generate.py 的 narration.pending.wav 保持受锁、分块、大小上限、WAV 时长核验和失败清理。film_templates 的 .part 保持下载校验与有效性检查顺序；Studio returned.mp4 保持体积限制、断传结果码、成片验收与 received 标记顺序。用流替身跑截断、依赖故障、成功三种路径。
- ASR 区分已知转录错误和正常空/词不匹配，在既有 alignment 诊断通道保留失败原因，继续旧比例回退且不调用另一服务。先核对 FunASRProvider 与任务失败出口的实际异常类型及共用记录字段。HTTP 返回形状和 timingSource 的序列化值保持原样。
- deserialize_config 被 __all__ 导出，按 ModelProviderConfig.from_dict 在模块级保留原名、签名 value 和校验行为。对其他 Studio 文件保留已有 scripts 导入布局。shot-polish 的三个独立脚本复用叶子函数，按正常脚本入口验证可导入；只在夹具/临时目录生成 HTML 或 JSON，保持原路径与载荷。
- OpenMotion 输出 newline、回传字幕时间戳、Studio 回执、浏览器宿主临时 HTML 以既有格式写出。生产静态文件保持现状。

## 直接相关测试

目录为 `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/tests`。单元表的命令把以下文件展开为子工作区对应的绝对路径。

- 可写 `test_wave2_direct_studio_atomic.py`
- 只读 `test_r276_direct_video.py`、`test_r276_direct_api.py`、`test_r276_direct_media.py`、`test_r226_funasr_words.py`、`test_film_templates.py`、`test_openmotion_import.py`、`test_pho_r05_promo_plan.py`、`test_model_provider_config.py`、`test_ps4_returned_candidate.py`、`test_p1a_installed_concat_return.py`、`test_concat_return.py`、`test_r226_drafts.py`、`test_r275_work_delete.py`、`test_video_workflow_atomic_receipts.py`

## 验收标准与完成条件

- 故障注入证明上传和下载不留下半成品，ASR 故障可区分且保持 proportional 行为，三个配方脚本仍可运行，20 处命中归零。
- 前台执行表中命令，测试通过且范围命中 0。起点已有失败须附同环境及相同选择器的 f0209ef 复现和范围探针。
- 文件只改上表，使用合成夹具，不调付费接口、不跑本机测试、不 push。验证后只在子工作区提交一笔，交提交号、真实退出码、探针输出和异常取舍。

## 依赖

U02 的共享入口提交已合入本子工作区起点。按 [接口表](/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/units/接口表.md) 选用入口，禁止复制原子写实现。

## 查重记录

- 新增依赖：无
- 新增公共函数：无
记录：/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-wave2/odw/units/接口表.md

## 规则卡短表

| 触发场景 | 必须做到 | 会失败的反例 | 检查命令 |
| --- | --- | --- | --- |
| BE-11 读失败 | 记录 ASR 失败并保持旧回退 | 识别报错与无匹配留下同样证据 | 单元表 |
| DEL-25 删除前查调用闭包 | 保留受支持导出和关键字签名 | 编辑设置页导入原名失败 | 单元表 |

## 固定规则

- 工作区主人是派你的会话 c3e72002-1207-4e55-9a02-7f4b2d8e2202，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。
