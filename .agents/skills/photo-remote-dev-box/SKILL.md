---
name: photo-remote-dev-box
description: 制作台 photo-content-os 的开发机操作。测试、门禁（含 R276 --real、R277）、拍图、渲染、调试服务一律经 scripts/rbox 在开发机执行。连不上就排队或停下报原因。传送和清理素材、换机、装机时也使用。
---

# photo-content-os 开发机：本机写，开发机跑

本技能是 photo-content-os 项目技能，本体在 `.agents/skills/photo-remote-dev-box/`（Codex 从这里读），`.claude/skills/photo-remote-dev-box` 是指过来的软链（Claude 从这里读）。`.gitignore` 忽略 `.agents/skills/*`（那是 harnessctl 生成的 Core 链接），本技能单独放行。改它按普通代码改动走：任务 worktree、需求卡、交付检查。

分工规则见 Harness Core `remote-dev-box-harness.md`，检查卡见 `devbox-split-guard-card.md`。本文件只写本项目的差异和踩过的坑。2026-10-27 第一次装机的完整时间线和提速分析见 `references/2026-10-27-setup-review.md`。

Claude、Codex、改代码和 Git 留在本机。测试、门禁、拍图、渲染、调试服务一律在开发机执行，禁止在本机执行。开发机不放 Claude、Codex 和 AI 凭据。

## 机器

| 项 | 值 |
|---|---|
| 任务调度 | `scripts/adapter.sh` 默认 `RBOX_HOST=auto`，由 Core 调度开发机。连接信息由本机 SSH 配置管理 |
| 任务素材 | 优先用项目登记的固定机 `he-dev`。上传、处理、清理都用同一别名，避免自动选到其他机器 |
| 装机记录 | 本机 `~/.local/share/photo-rbox/devbox-deploy-times.tsv`，按 Harness 的 9 列格式记录，失败也记 |

## 一个脚本：`scripts/rbox`

```bash
R=.agents/skills/photo-remote-dev-box/scripts/rbox      # 在仓库根或任务 worktree 根下
$R run  "$PWD" -- .venv/bin/python -m pytest -q tests/test_r280_light.py      # 单项，前台
RBOX_QUEUE=heavy $R bg full "$PWD" -- .venv/bin/python -m pytest -q tests      # 全量，后台排队（10-27 实测 4 分 30 秒到 5 分）
$R wait full                                                                   # 等它结束，回传末尾和退出码
$R log full 'FAILED'                                                           # 只看匹配的行
$R pull --job full ~/.photo-content-os/evidence/R2xx-任务  # 从指定任务拉回截图、帧
$R list "$PWD"                                            # 查看代码同步清单
RBOX_HOST=he-dev $R status                                # 查看固定机状态
RBOX_HOST=he-dev $R ai-check
RBOX_HOST=he-dev $R exposure-check
```

- **在线判定**由 Core 调度。开发机连不上、未登记或状态读不到时，排队或停下报原因，禁止转到本机执行。后台任务用 `$R wait <任务名> 60` 等回执，返回 1 表示还在跑，继续等。
- **代码同步**只推 Git 跟踪的文件和未忽略的新文件，再按 Core 和项目排除规则过滤。任务素材走下文单独的传输命令。
- **排队**时全量、门禁、渲染用 `RBOX_QUEUE=heavy`，只开一个浏览器的拍图用 `light`。

## 开发机上的目录

| 本机路径 | 开发机 |
|---|---|
| `/Users/vsiyo/Desktop/创业项目/内容创作/production-desk`（主目录） | 软链到 `/root/pco`。`.venv`、`.tools` 装在这里 |
| `/private/tmp/task-worktrees/`、`~/.local/share/task-worktrees/` | 固定机上两处都软链到 `/root/pco-wt` |
| `/Users/vsiyo/Desktop/Opensource_Tool/Harness_Engineering/Core` | Core 自动同步远端开发机技能。运行门禁前另核对所需的 `UI_COPY_QUALITY_CHECKER` 是否可用 |
| `~/.photo-content-os` | 固定机同名路径软链到 `/root/.photo-content-os`，门禁、渲染写入 `evidence/` |
| `~/Desktop/照片筛选`（素材根） | 固定机同名路径软链到 `/root/media-root`，按任务单独上传至 `/root/media-root/tasks/<任务名>/` |
| — | `/root/.prbox`：日志、排队锁、`bin/`（ffmpeg、ffprobe、with-macos-cp）、`shims/`、每个任务自己的 TMPDIR |

rbox 给每个命令设好的环境变量：`LOCAL_MEDIA_ROOT`、`HARNESS_CORE`、`UI_COPY_QUALITY_CHECKER`、`VIDEO_RENDER_PLAYWRIGHT_MODULE`、`PLAYWRIGHT_MODULE`、`VIDEO_RENDER_BROWSER`、`VIDEO_RENDER_TEST_BROWSER`、`DIRECT_VIDEO_FONT`、`VIDEO_RENDER_TEST_FONT`。

## 门禁

```bash
RBOX_QUEUE=heavy $R bg r276 "$PWD" -- node scripts/direct_video/frontend_gate.mjs --checks-only
RBOX_QUEUE=heavy $R bg r278 "$PWD" -- env DIRECT_GATE_PORT=8768 R278_DESIGN_MEDIA_ROOT=/root/pco/docs/design-drafts/page-script-to-video--style-and-rescript--Pho_R278/img node scripts/direct_video/rescript_frontend_gate.mjs --checks-only
```

| 门禁 | 在哪跑 | 10-27 结果 | 要的数据 |
|---|---|---|---|
| R276 `frontend_gate.mjs --checks-only` | 开发机 | PASS，26 次设计比对 | 合成数据，不用传 |
| R278 `rescript_frontend_gate.mjs --checks-only`（含 R282、R283） | 开发机 | PASS，54 次合同比较 | 一个作品的 `job.json` 和设计图 |
| R277 `revision_frontend_gate.mjs --checks-only` | 开发机 | 未验证，中文字体导致标注框位置检查未通过 | Studio 状态、标注证据和关联素材 |
| R276 `--real` | 开发机 | 未验证 | 整份 studio-r276 |

### R277 的字体问题

开发机已通过夹具、真实首屏和标注回放。镜头未固定中文字体，开发机的 Noto 和原夹具使用的苹方行高不同，标注框高度相差 5–9 像素。字体步骤尚未跑通，完整门禁须如实标为**未验证**。字体修复另开任务。数据备齐后在同一台开发机运行：

```bash
RBOX_HOST=he-dev RBOX_QUEUE=heavy $R bg r277 "$PWD" -- with-macos-cp env DIRECT_GATE_PORT=8768 R277_SOURCE_STATE=/root/.photo-content-os/studio-r278 node scripts/direct_video/revision_frontend_gate.mjs --checks-only
```

R277（以及 R276 `--real`）复制 Studio 状态时写死了 macOS 的 `/bin/cp -cR`（GNU cp 没有 `-c`）。不改门禁代码（它们受 R276、R277 验收卡保护，改了要重新递交那两张卡），用 `with-macos-cp`：它在单独的挂载命名空间里把 `/usr/bin/cp` 换成只认 `-cR` 的替身，只对被它包住的命令生效，开发机上别的进程看到的还是原来的 cp。

## 真实数据和隐私

用户同意照片、视频、音频传到开发机，优先用 he-dev 固定机。私人素材不进 Git、不随代码推。只传任务需要的文件或目录，处理完立即删除远端任务副本。真实 Studio 数据按门禁所需单独准备，测试素材现造。禁止把私密配置、密钥或凭据混入素材。

```bash
# media-push <任务名> <本机文件或目录…>
RBOX_HOST=he-dev $R media-push review-01 "$LOCAL_MEDIA_ROOT/图 1.jpg" "$LOCAL_MEDIA_ROOT/片段"
# 处理时同样指定 RBOX_HOST=he-dev，输入目录为 /root/media-root/tasks/review-01/
# media-clean <任务名>
RBOX_HOST=he-dev $R media-clean review-01
```

任务名仅用英文字母、数字和连字符，每个任务取独立名字。目录保留最外层目录名。传输中断后用相同任务名和原参数续传，核对件数和字节数成功后再处理。清理只删除指定任务目录，不动本机原件和其他任务。连接失败就停下报原因，清理失败须保留任务名和机器别名以便重试。

代码清单排除 `evidence/`、`agents-results/`、`.env*`、`*.pem`、`*.key`、`auth.json`、`.claude*` 和 `.codex*`。用 `test_push_rules.sh` 自测。用 `rbox ai-check` 检查开发机上的 AI 和凭据，用 `rbox exposure-check` 检查公网暴露。

## 临时机自动准备（2026-12-22 起）

租到临时机时，`rbox run` 同步完代码会先跑 `scripts/prep_remote.sh`，不用手工装：

- `.venv` 按 `requirements-dev.txt` 用 uv 建，同一台机上没变就跳过（显示 `[photo] .venv HIT`）。机器上没有 uv 时先从同一个镜像装 0.9.5 到用户目录，只用 python3 标准库，核对 SHA256。默认不装 torch、torchvision、open_clip_torch、musicdl；要用就在命令前加 `PHOTO_FULL_DEPS=1`。
- ffmpeg 9.1 从本机缓存 `~/.local/share/photo-rbox/ffmpeg-n9.1-linux64.xz` 上传，两头都核对 SHA256。缓存缺失或校验不符时直接失败，不会退回系统自带的 6.1（6.1 不支持 `-/filter_complex`）。缓存丢了：从 BtbN 的 9.1 Linux64 GPL 包取出 `ffmpeg` 单独压成 xz，新文件的 SHA256 写进 `scripts/adapter.sh`。
- 浏览器工具按 `third_party/edit-tools.lock.json` 安装在 `~/.local/share/photo-rbox/`。Node 24.13.0 核对 SHA256，Playwright 1.61.1 通过仓库的 npm 锁文件安装，只下载 Chromium 1228 无头版。沿用 `RBOX_MIRROR_NODE`、`RBOX_MIRROR_NPM` 和 `RBOX_MIRROR_PLAYWRIGHT`，缺系统库时用免密 sudo 补齐。首次启动核对浏览器版本，锁文件没变且组件齐全时显示「浏览器 HIT」。
- 安装失败时看 `[photo] 浏览器不可用` 后的原因。四个浏览器变量会一起清空，依赖它们的测试可明确跳过，其他测试继续跑。固定机仍用主目录的 `.tools`。
- 一次要跑几条命令，用 `rbox hold -- bash <脚本>` 包起来，几条共用一台机，只准备一次。

## 换机器（到期、换线路）

1. 核对 Harness 项目登记与本机 SSH 别名，按 Core 换机流程确认目标和放行记录，地址、端口只改 SSH 配置。
2. 固定机在本机命令行设 `export RBOX_HOST=he-dev`，用 `$R init` 建路径，`$R setup` 同步主目录并安装依赖。临时机按上节自动准备。
3. 用 `$R status`、`$R ai-check`、`$R exposure-check` 核对机器，按任务单独准备数据，在开发机跑全量和门禁。数据和字体不齐的项目标为未验证，处理完清理任务素材。
4. 记录装机结果、用时及失败原因。

## 新机器上踩过的坑（都已写进脚本）

| 坑 | 现象 | 处理 |
|---|---|---|
| 新镜像没有 tmux、pip、curl | `rbox bg` 起不来；`python3 -m pip` 报 No module named pip | setup 第一步 apt 装 tmux、curl；uv 从 GitHub 发布页下 |
| uv 下不到本机的 Python 补丁版 | 本机 3.13.16，uv 0.9.5 只有 3.13.9 | 用 3.13.9；第三方包按本机 freeze 装，141 个版本一样 |
| PyPI 上 Linux 的 torch 默认带 CUDA | 多拉约 2.5 GB nvidia 包 | torch、torchvision、torchaudio 用阿里云 pytorch-wheels 的 `+cpu` 版 |
| OpenChatCut 的 onnxruntime-node | Linux x64 上去 NuGet 下 CUDA 附加文件，下载被 302 重定向，脚本不跟，`npm ci` 整个失败 | `ONNXRUNTIME_NODE_INSTALL=skip`（CPU 版本来就在 npm 包里） |
| 开发机直连 GitHub 发布文件 100–200 KB/s | ffmpeg 157 MB 下了 10 分钟才到 89 MB | 本机下载（约 2 MB/s，54–64 秒）+ 单独连接限速上传（约 58 秒） |
| BtbN 的 master 版 ffmpeg | 删了 `-filter_complex_script`，开发机上烧字幕的测试全挂 | 钉 `ffmpeg-n9.1-latest`，和本机 Homebrew 9.1 同版（9.0 的下载地址 2026-12-22 已是 404） |
| 测试写死 macOS 字体路径 | `tests/test_r277_boxes.py` 报 `lstat '/System'`；`test_pf_video_pipeline.py` 找不到 Arial | 同一路径放链接：STHeiti Medium → Noto Sans CJK Bold，Arial → Liberation Sans。字形不同，只保证能跑 |
| 没有 melt | `melt_unavailable` | apt 装 melt 7.4.0（本机 Kdenlive 是 7.39.0，有两项像素测试因此红） |
| 副本没有 `.git` | `git ls-files` 退出码 128 | 裸仓库 + 推送后 `reset --mixed`；`--no-checkout` 建出来的索引是空的，新建时一定要 reset（10-27 第一次漏了，3563 个文件全显示成已删除） |
| 门禁复制 Studio 状态用 `cp -cR` | `cp: invalid option -- 'c'` | `with-macos-cp` |
| 素材根指到空目录 | 门禁打开的作品页出不来：`workspace_not_found`、`workspace_outside_media` | 素材根用本机默认的同名路径 `~/Desktop/照片筛选`，软链到 `/root/media-root` |
| 门禁默认把证据写到 `~/.photo-content-os/evidence` | 开发机上落到 `/root` 下，`rbox pull` 用本机路径拉不到 | 开发机上 `~/.photo-content-os` 的同名路径软链到 `/root/.photo-content-os` |
| `$变量` 后面直接跟中文标点（Core E-86） | `rbox setup` 最后一行 `DEPLOY_LOG…: unbound variable`，退出码 1 | 写 `${变量}`；`scripts/lint_scripts.sh` 用 perl 按字节查，改脚本后必跑 |

## 已知的红（开发机全量）

每 6 小时检查一次 `origin/dev`，有新提交才跑全量。用 `python3 scripts/tooling/full_suite.py photo status` 查看结果。
全量测试按文件并行跑（最多核数 × 5 ÷ 8 个），最长的五份先开跑，`test_r276_direct_video.py`、`test_r277_api.py`、`test_r276_direct_api.py` 三个卡时间的等其余跑完再逐个单独跑。
全量先校验策划台真包的 SHA-256，再装进独立环境副本。免费机缺少思源黑体时会自动安装 `fonts-noto-cjk`。
带真包的临时机任务会补装缺失的 `melt`，并从同级 `planning-desk` 已提交的 OpenAPI 取视频校验所需的定义，供 `PF_MC_OPENAPI` 使用。

- 2026-10-27 第一次跑：1204 过、12 红、36 跳过。其中 9 项本机同样红，是代码的问题，已在「剪第一版时烧字幕在新版 ffmpeg 上恢复正常」（R312）里修掉：烧字幕的 `-filter_complex_script` 和场景抽帧的 `-vsync` 在 ffmpeg 9 里已删除，分别改成 `-/filter_complex <文件>`、`-fps_mode`；一项测试还查浅色界面之前的深色令牌。
- 修完后（R312）：1214 过、3 红、36 跳过。剩下的 3 项都是开发机环境差异：`test_obsidian_doc_sync.py` 里用系统 python 跑同步检查的一项（开发机上没有 Obsidian 库）；`test_pf_video_pipeline.py::FrameMappingTests::test_every_frame_matches_retained_source_clock` 和 `test_pipeline_backends.py::MeltPipelineTests::test_overlay_and_subtitle_pixels_are_rendered`（melt 7.4 对本机 7.39）。
- 升级 ffmpeg 后先在开发机跑一遍全量，注意检查场景抽帧是否返回空结果。

## 失败先分类

环境问题（ENOENT、缺命令、退出码 127）先补开发机依赖。计时类断言失败或 CPU 空闲接近 0 时，在空闲开发机上单跑失败命令，核对解释器、字体和依赖版本。稳定复现后再修代码。

## 和本机不一样的地方（2026-10-27）

| 项 | 本机 | 开发机 |
|---|---|---|
| Python | 3.13.16（Homebrew） | 3.13.9（uv 下的独立版），第三方包同版 |
| PyTorch | 2.8.0 | 2.8.0+cpu |
| ffmpeg | 9.1（Homebrew） | 9.1（BtbN 静态版） |
| melt | 7.39.0（Kdenlive 自带） | 7.4.0（Ubuntu 22.04） |
| 中文字体 | STHeiti Medium、苹方 | Noto Sans CJK（STHeiti 路径链到 Noto Bold） |
| Arial | 系统自带 | 同一路径链到 Liberation Sans |
| 浏览器 | `~/Library/Caches/ms-playwright`（1228） | 主目录 `.tools/browsers`（1228） |
| Obsidian 库 | iCloud 里的自媒体库 | 没有 |

## 提速：10-27 第一次装机为什么用了 99 分钟

详见 `references/2026-10-27-setup-review.md`。下次照这几条做：

1. **装环境时别串行等**：依赖下载可与开发机装包并行，Studio 数据按任务单独准备。
2. **先补环境再跑全量**：开工就派子代理盘点「测试读了仓库外的什么」（字体、melt、git、证据目录、Studio 数据、macOS 命令），补齐了再跑第一遍全量；10-27 多跑了一遍全量、多查了一轮，约 10 分钟。
3. **数据只传门禁读的**：先 `grep` 门禁读哪些路径再传；10-27 为一个 44 KB 的 job.json 传了 806 MB。用户同意上传后立刻开始传。
4. **代码一次冻结再派交付**：交付准备开始后再改代码，验收物就作废、要重做一轮。派之前自己先把边界情况测一遍（例如检查器缺失、开发机连不上）。
5. **交付检查一次过**：建任务 worktree 时用 `--with` 把旧卡的 `agents-results/<日期>/<目录>` 带上（G16 要读它们的合同）；需求卡的验收步骤只用允许的动词开头（打开、发送、检查、查看……，清单在 Core `acceptance-handoff/references/readability.json`），不写路径和代码术语。
6. **不空等**：等安装、等上传、等全量时，用后台命令加通知，同时写任务单、验收合同或排查下一件事。
