<!-- drive-task-kind: unit -->

# 制作台 · 启用 `dev` 集成支声明并补齐 `rbox` 同步 `--no-verify`

## 背景

用户已批准为制作台（`production-desk`）创建 `origin/dev`（总控已从 `origin/main` `adb8c29c1418` 推送建立）并按集成分支流程修复开发机同步误触发本地重型 `pre-push` 钩子的问题。

根因：`.agents/skills/photo-remote-dev-box/scripts/rbox` 第 128 行执行 `git -C "$p" push -q --no-thin "$HOST:$BARE" "+$commit:refs/rbox/$(basename "$p")"` 同步代码到开发机裸仓库时漏传 `--no-verify`（寸木 `adapter.sh` 第 257 行已带 `--no-verify`），导致每次 `rbox sync/run` 在本机触发全量交付检查（实测 51.6 秒、退出 3）。

同时 `.harness/overlays/project-harness-adapter.yaml` 第 4–6 行注释已注明「以后开了 dev，再把 integration 改成 dev」。本单在独立稀疏工作区 `/Users/vsiyo/.local/share/task-worktrees/production-desk-rbox-dev-fix`（已建好，基于 `origin/dev`）完成两处小改并推到 `origin/dev`（绝不推 `main`，绝不碰脏主检出）。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| PCO-RBOX-DEV 补 `rbox --no-verify` 并声明 `integration: dev` | `/Users/vsiyo/Desktop/创业项目/内容创作/production-desk/.agents/skills/photo-remote-dev-box/scripts/rbox`、`/Users/vsiyo/Desktop/创业项目/内容创作/production-desk/.harness/overlays/project-harness-adapter.yaml` | `rbox` `git_align()` 第 128 行与 `project-harness-adapter.yaml` `branches.integration` | `git push "$HOST:$BARE" "+$commit:refs/rbox/..."` 增加 `--no-verify`；`branches.integration` 由 `main` 改为 `dev` 并更新注释 | `/bin/bash -n '/Users/vsiyo/.local/share/task-worktrees/production-desk-rbox-dev-fix/.agents/skills/photo-remote-dev-box/scripts/rbox'` | `bash -n` 退出 0；`rbox` 推裸库命令包含 `--no-verify` 且不改动 `origin` 推送逻辑；`branches.integration: dev` 与 `branches.release: main` 合法；通过正常钩子推 `origin/dev` 并 `finish` 工作区。 |

## 查重记录

- 新增依赖：无
- 新增公共函数：无

记录：`/Users/vsiyo/Desktop/Opensource_Tool/Harness_Engineering/docs/tasks/he-gate-tiering-antirebound/reuse-check.md`

## 实施和验收

1. 在工作区 `/Users/vsiyo/.local/share/task-worktrees/production-desk-rbox-dev-fix`（已创建，勿重复 `create`）修改 `.agents/skills/photo-remote-dev-box/scripts/rbox` 第 128 行，把 `git -C "$p" push -q --no-thin "$HOST:$BARE"` 改为 `git -C "$p" push --no-verify -q --no-thin "$HOST:$BARE"`，并简写一行注释说明「推开发机裸库镜像同步，非远端交付，避免在本机触发 pre-push」。
2. 先提交第 1 笔（只改 `.agents/skills/photo-remote-dev-box/scripts/rbox`，命中 `machine_only_paths` 二级）：尾注连续写 `Acceptance: machine — rbox 同步脚本属 machine_only_paths，经语法与行为验证` 与 `Lesson-Skip: 其他: 同步工具补齐 --no-verify 对齐寸木，不涉及业务代码`。再用 `task_worktree.py evidence --task pco-rbox-dev-fix --run-id rbox-dev-1 --date 2026-11-28 --cmd "/bin/bash -n '/Users/vsiyo/.local/share/task-worktrees/production-desk-rbox-dev-fix/.agents/skills/photo-remote-dev-box/scripts/rbox'" --cmd "/opt/homebrew/opt/python@3.12/libexec/bin/python3 -c \"from pathlib import Path; s=Path('/Users/vsiyo/.local/share/task-worktrees/production-desk-rbox-dev-fix/.agents/skills/photo-remote-dev-box/scripts/rbox').read_text(); assert 'push --no-verify -q --no-thin' in s\""` 记录机器 PASS 证据（如未自动折叠则以独立证据提交带上 `Lesson-Skip: 其他: 记录机器验证证据`）。
3. 再修改 `.harness/overlays/project-harness-adapter.yaml`：将第 4–6 行 `branches.integration` 改为 `dev`（保留 `branches.release: main`）并更新第 4 行注释说明已建立 `dev` 集成支、发布仍在 `main`。用 `/opt/homebrew/opt/python@3.12/libexec/bin/python3 -c "import yaml; d=yaml.safe_load(open('/Users/vsiyo/.local/share/task-worktrees/production-desk-rbox-dev-fix/.harness/overlays/project-harness-adapter.yaml')); assert d['branches']=={'integration':'dev','release':'main'}"` 校验 YAML 合法。提交第 2 笔，尾注连续写 `Acceptance: none — 用户授权建 dev 集成支，仅更新分支声明，无产品代码改动` 与 `Lesson-Skip: 其他: 仅更新集成支声明，无业务改动`。
4. 切勿对真实 `origin` 使用 `--no-verify`！通过正常钩子执行 `git push origin HEAD:dev`（如远端有新提交则先 rebase 再推）。确认 `origin/dev` 更新后，回到主检出目录运行 `task_worktree.py finish /Users/vsiyo/.local/share/task-worktrees/production-desk-rbox-dev-fix --merged-into origin/dev`，汇报最终提交 SHA、各命令退出码与实际输出末尾。

## 规则卡短表

| 触发场景 | 必须做到 | 会失败的反例 | 检查命令 |
| --- | --- | --- | --- |
| OPS-05 | 改动 shell 脚本后运行 `bash -n` 校验语法且保持 `set -euo pipefail` | 语法错误导致 `rbox` 无法启动 | `/bin/bash -n '/Users/vsiyo/.local/share/task-worktrees/production-desk-rbox-dev-fix/.agents/skills/photo-remote-dev-box/scripts/rbox'` |
| DEL-02 | 只推 `origin/dev`、走正常 `pre-push` 钩子、绝不推 `main`、绝不碰主检出脏文件 | 误推 `main` 或用 `--no-verify` 推 `origin` | `git push origin HEAD:dev`（无 `--no-verify`） |

## 固定规则

- 工作区主人是派你的会话 c905083a-3bc8-447a-b4a8-8968921ab59d，你是它派的执行方，不运行 claim、adopt，不为身份停下。
- 只在自己的任务工作区改动，只提交任务单授权范围内自己的改动，不回退或提交别人的改动，不杀别人的进程。其他线造成的失败只列出，由总控协调。
- 测试、构建、服务在前台跑完才读结果；服务用完自己停。汇报前确认自己起的后台命令已经结束；不以后台任务或稍后通知代替退出码。
- 每个单元只跑任务单的一条验证命令并保留真实退出码；有管道启用 pipefail。可能很长的输出（测试日志、rbox status 这类状态命令、生成文件、整份源码）不整份打印：日志和状态只读 tail -40 或 rg 出要的行，源码先 rg -n 定位再 sed -n 读区间；单条命令输出预计超过 200 行先截断。`rg` 带 `--max-columns 300`，只要文件名时用 `rg -l`。实现完成后的验收验证首次失败最多再改一次；仍失败交回 tail -40、真实退出码和 git diff --stat。写新功能时测试先红（含新组件未建导致的编译失败）、门禁命中按门禁给的修法修，都不算这里的失败，不停下。
- 任务单没覆盖的取舍，按最简单、与现有代码和用户已定规则一致来定，写进汇报「替总控定的」。只有改安全模型、稿外可见内容、需要用户本人签名或凭据、删除用户数据或改别人未提交的工作才停。
- 环境、路径、尾注、编号、缺文件、格式等机械问题就地修；门禁断言仍失败、需看图判断或证实重叠时交总控。持锁时遇到后者，先回到可重试状态并放锁。
- 写明的路径和实际实现不一致时沿 part 声明和调用链定位；确认仍在任务归属内且没有别的工作区在改，再修正并汇报。
- rbox wait <任务> 60 返回 1 表示还没跑完，继续前台等到真实结果或任务单写定的时限；到点说明仍在等什么。
- 证据命令只含直接涉及的模块测试、推送钩子要求的整仓名单和相关格式检查；额外模块另跑另报，已核实的基线红灯也另报。
- 推集成分支只跑 pre-push 逐提交检查。G16、完整 check-delivery 和交付卡留给发布分支同步。只需重拍的前端改动在线内跑门禁，合并后按项目入口登记重拍。
- 验证命令写明文件路径和解释器的绝对路径。模块名、Git 引用、-c 的值、URL 与无斜杠参数沿用其本身的写法。
- 怀疑旧红时对照干净基线、失败提交的父提交和当前提交，汇报各自退出码和通过数；基线已有的失败交总控。
- 汇报原因、现状这类结论时，每条标 A（已验证，附命令和原始输出）、B（强推断，写依据）或 C（推测）；只有 A 能写成事实，B、C 写明还差什么验证。要对照原版做出一样的东西时，同一批输入同时喂原版和新版，逐项比对、差异记表，清零才算完成。
- 有编号清单且任务单允许提交时，按完成项提交并在说明里写项号；清单完成后汇报。每条验证写真实退出码；开发机结果附原始末尾，未运行就写未运行。
- 备用开发机由任务单或提示给完整命令和工作目录，收到更正时先重读被点名的小节，再按更正后的命令继续。
- 工作区搬过家时总控开新线程。提示写明当前工作区和已有产物，执行方按记录从断点做起。
- 任务单有「规则卡短表」就按短表做，不整份读两份写代码规则卡，也不为它跑前端登记或交稿检查；开场说明里的总目录只按任务类型找相关的行。
