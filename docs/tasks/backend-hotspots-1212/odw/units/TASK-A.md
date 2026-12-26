<!-- drive-task-kind: unit -->

## 背景

仅离线代码与替身，不真跑、不调付费接口。

P0 环境前置检查。执行边界以 `~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/03-收敛稿.md`、`~/Desktop/创业项目/内容创作/production-desk/docs/tasks/backend-hotspots-1212/odw/04-方案.md` 为准。证据和反例口径见 `~/Desktop/创业项目/内容创作/production-desk/agents-results/2026-12-12/backend-hotspots/report.md` 第三、四节。

## 单元

| 单元 | 文件（写集白名单） | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| A P0 环境前置检查 | 新建 `~/Desktop/创业项目/内容创作/production-desk/scripts/video_tools/ffmpeg_capabilities.py`、`~/Desktop/创业项目/内容创作/production-desk/scripts/video_tools/video_subtitles.py`、新建 `~/Desktop/创业项目/内容创作/production-desk/scripts/quality/backend_hotspots_preflight.py`、`~/Desktop/创业项目/内容创作/production-desk/tests/test_pf_video_pipeline.py`、新建 `~/Desktop/创业项目/内容创作/production-desk/tests/test_backend_hotspots_preflight.py` | `burn_subtitles`、`FrameMappingTests.setUpClass`、现有 doc-sync checker 和安装态 `installed` fixture 的前置边界 | 加共用 FFmpeg 能力探针及按验证范围选择的前置入口，先阻塞后续昂贵操作。 | `'~/Desktop/创业项目/内容创作/production-desk/.agents/skills/photo-remote-dev-box/scripts/rbox' run "$PWD" -- /usr/bin/env OBSIDIAN_ROOT="${OBSIDIAN_ROOT:?设置开发机可访问的协议文档根绝对路径}" /bin/bash -c '"$PWD/.venv/bin/python" "$PWD/scripts/quality/backend_hotspots_preflight.py" --profile long && exec "$PWD/.venv/bin/python" -m pytest -q "$PWD/tests/test_backend_hotspots_preflight.py" "$PWD/tests/test_direct_video_subtitles.py" "$PWD/tests/test_pf_video_pipeline.py" "$PWD/tests/test_obsidian_doc_sync.py"'` | 三组前置条件各有红绿证据；H 收到锁定摘要预检回执。 |

- 目标层：medium
- 基准 `~/Desktop/创业项目/内容创作/production-desk`。白名单映射到授权 worktree。总控从含上游补丁的验证 worktree 根执行，`$PWD` 为绝对路径。执行方交独立补丁和轻量语法检查；总控在开发机跑 pytest。旧断言和保护绑定冻结。
- 既有文件在白名单内时也只有本卡列出的实现/夹具改动；旧断言及覆盖条件冻结。白名单外共享文件、生产数据、真实素材和既有安装环境均无授权写入。使用临时素材、故障注入和替身服务，禁止真实付费调用、提交、推送、部署。

## 依赖与回执

- 无产物依赖。

## 验收标准

- 实现按二进制真实路径、size、mtime_ns 和构建指纹识别的有界探针。按实际入口校验 drawtext、字幕字体及当前 `-/filter_complex` 参数，用带空格路径与中英合成输入覆盖 B05 回归。探针与实际命令使用同一二进制；替换同名构建或改变所需字体时重验。烧字幕只在实际需要相应能力的分支调用；给 PF 视频测试只加准备阶段调用。
- 新入口 `backend_hotspots_preflight.py` 定义 `--profile long` 和 `--profile installed`。long 校验该范围实际需要的 FFmpeg 和文档同步，使用原 contract、显式 `OBSIDIAN_ROOT` 和同一 checker；涉及安装态的批次使用 installed 步骤再启动。installed 读取 `P1A_AGENT_WHEEL`、`P1A_AGENT_WHEEL_SHA256`，强制绝对可读文件与独立传入的有效 SHA-256，扫描后不联网下载安装。命令非零区分根因。不给常规 pytest 自动加全局前置。
- 用假 FFmpeg 注入缺滤镜、缺字体、坏参数和失败退出，用临时源与目标测文档缺失/漂移，用临时文件测 wheel 缺失和摘要错配，验证均在转码、启动长测或安装之前停止。正常环境核对同一原测试清单、字幕内容与音轨，记录探针次数、失败反馈时间和整轮通过用时。
- 交付给 H 的回执是前置入口的可用版本与一份实际锁定 wheel 的预检记录（来源提交、预期摘要和本地文件摘要、退出码）。总控提供开发机输入；合成 wheel 负例只能证明检查逻辑。共享 Harness 验收脚本按证据路径做只读核对，保留越界拒绝。

## 规则卡短表

| 触发场景 | 必须做到 | 会失败的反例 | 检查命令 |
| --- | --- | --- | --- |
| BE-11 依赖读取失败 | 区分缺项、不可读和错配；退出码指向实际阻塞。 | 轮子摘要错配后仍开始安装。 | 见上方验证命令 |
| TEST-04 合成回归 | 按 FFmpeg 字体与滤镜、文档、安装包分别注入。 | 只验证假服务通过。 | 见上方验证命令 |

## 查重记录

- 新增依赖：无
- 新增公共函数：共用 FFmpeg 能力探针与 preflight CLI

记录：未引入第三方依赖。共享探针供字幕和视频测试使用；复用现有文档检查和 SHA-256 标准库。

## 固定规则

- 工作区主人是派你的会话 01a26a08-e51f-7941-a9e4-b53c2680df46，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。
