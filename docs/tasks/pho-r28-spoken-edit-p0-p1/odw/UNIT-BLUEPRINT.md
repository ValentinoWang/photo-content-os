# Pho_R28 五单元并行拆单蓝图（供子总控使用 ODW split / fanout 并行推进）

以下 5 个单元文件归属互不重叠，可最大限度并行派发一线执行方（执行前请按 `odw` 走 `units.py` / `dispatch.py split-check` + `fanout`，每单元完成后按验收命令核验，全部完成后新开只读线程做 `odw.py review` 盲审）。

## U1｜P0-2 帧率与色彩边界（独立可并行）
- **允许修改文件**：
  - `scripts/edit_backends/constants.py`
  - `scripts/edit_backends/editors/concat_adapter.py`
  - `scripts/video_tools/video_subtitles.py`
  - 新建 `tests/test_spoken_hdr_fps_roundtrip.py`
- **改法**：
  1. Concat 工程创建改为按主源片真实帧率（保留 60fps，仅无法探测时回退 `FPS=30`），并在往返读回中校验实际帧率；
  2. `_export` 支持并透传任务交付规格（帧率、HDR/色彩传递/位深；不支持或读不到时显式报错，绝不静默降级为 SDR/30fps）；
  3. `video_subtitles.py` 的 `burn_subtitles` 保护 10-bit HDR 边界（输入为 HLG/PQ/bt2020/10-bit 时默认保留 10-bit HLG，仅在显式要求 SDR 时转换，禁止无提示压成 8-bit `yuv420p`），并支持终版前非破坏校验模式。
- **开发机验证命令**：
  `.agents/skills/photo-remote-dev-box/scripts/rbox run "$PWD" -- .venv/bin/python -m pytest -q tests/test_spoken_hdr_fps_roundtrip.py tests/test_p1a_installed_concat_return.py`
- **完成条件**：60fps 与 10-bit HLG 运行时合成视频往返校验全绿，原有 Concat 与字幕测试无回归。

## U2｜P0-1 多段口播粗剪到 Concat、填充词与顶栏批注轨（独立可并行）
- **允许修改文件**：
  - `scripts/creative/spoken_edit.py`
  - `scripts/edit_backends/precut.py`
  - 新建 `scripts/creative/spoken_batch_roughcut.py`
  - 新建 `tests/test_spoken_batch_roughcut.py`
- **改法**：
  1. 新建 `spoken_batch_roughcut.py` 提供「多段原片 + 书面稿 + 交付规格（目标时长、帧率、HDR、字幕模式）」统一粗剪入口，支持多 take 跨文件合并选优与脱稿低对齐率安全回退，复用 `concat_adapter.generate_from_edl` 输出多源无损 Concat 粗稿（终版导出前字幕与顶栏批注黄字保持独立轨不烧死）；
  2. 在 `spoken_edit.py` 增加可配置口水填充词候选检测（如「就是说、那么、一个、其实」等，按词级边界给候选提示，默认不做强制自动硬删）；
  3. 定义独立顶栏批注轨（overlay annotation track）数据结构并输出到无损交接/粗稿；
  4. 区分本机词级转写运行时未安装（如缺 `funasr`）与转写失败的明确错误码。
- **开发机验证命令**：
  `.agents/skills/photo-remote-dev-box/scripts/rbox run "$PWD" -- .venv/bin/python -m pytest -q tests/test_spoken_batch_roughcut.py`
- **完成条件**：多段运行时合成口播（含口水词、重录、顶栏批注）能稳定产出无损粗稿与候选清单，既有 `spoken_edit` 测试全过。

## U3｜P0-3 跨剪点防错、成片验收与安全门禁扩展（独立可并行）
- **允许修改文件**：
  - `scripts/creative/review_output_video.py`
  - `scripts/check_repository_safety.py`
  - 新建 `schemas/spoken-edit-benchmark.schema.json`
  - 新建 `tests/test_spoken_output_qa.py`
- **改法**：
  1. 在 `review_output_video.py` 新增按任务规格可配置的口播 QA 检查（绝不写死全局常量）：按原片时间轴核算累计倍速上限（抓 1.2×1.2=1.44x）、短间隔连续碎切提示（抓 1 秒内多刀与过短片段）、色彩传递/位深/帧率与交付规格一致性校验、逐段源音同步偏移校验（抓 12–16ms 局部偏移）及句尾截断风险提示；
  2. 新建脱敏过程数据合同 `schemas/spoken-edit-benchmark.schema.json`，并在 `tests/test_spoken_output_qa.py` 用运行时 `ffmpeg` 动态合成五类负例（吞字/碎切/局部偏移/二次叠速/色彩降级）与正例回归；
  3. 扩展 `scripts/check_repository_safety.py` 的 `privacy_scope` 以覆盖新增数据合同/基准文本目录并补单测。
- **开发机验证命令**：
  `.agents/skills/photo-remote-dev-box/scripts/rbox run "$PWD" -- .venv/bin/python -m pytest -q tests/test_spoken_output_qa.py tests/test_repository_safety.py tests/test_repository_privacy.py`
- **完成条件**：五类合成负例稳定检出、正例全绿，`check_repository_safety.py --base origin/main` 退出码 0。

## U4｜P1 内部不可变版本账本与本机私有过程案例库（独立可并行）
- **允许修改文件**：
  - 新建 `scripts/creative/delivery_ledger.py`
  - 新建 `tests/test_delivery_ledger.py`
  - 本机仓库外新建 私有案例清单 `case-manifest.json`（不进 Git）
- **改法**：
  1. 实现 `delivery_ledger.py`：不可变追加式操作链、三级修改归因（已确认人工修改 / AI 建议修改 / AI 推断修改）、局部撤销（如加镜像后撤销回退到底板）、已删历史版本显式标记 `missing`、对外导出视图仅暴露当前交付版；
  2. 在仓库外 私有案例目录 生成只读索引清单（记录 Downloads 原片与美颜版 sha256、缓存纯文本脚本/plan/ass/qa 索引、22 个已删旧版标 `missing`、最终 74s 标为最后交付偏好标签），不复制大体积原视频，不进 Git。
- **开发机验证命令**：
  `.agents/skills/photo-remote-dev-box/scripts/rbox run "$PWD" -- .venv/bin/python -m pytest -q tests/test_delivery_ledger.py`
- **完成条件**：账本追加/撤销/缺失标记/单一交付视图单测全绿，本机私有清单校验通过且仓库安全门禁退出码 0。

## U5｜数字人离线回归全量测试与零费用干跑验证（独立可并行）
- **允许核查文件**：
  - `scripts/avatar/videoretalk.py`
  - `scripts/video_tools/generate_avatar_clip.py`
  - `tests/test_avatar_videoretalk.py`
  - `tests/test_avatar_http_oss.py`
- **改法**：
  1. 在开发机运行全部数字人单元测试并确认全绿；若发现真实 bug 则做最小修复并补单测；
  2. 运行离线干跑命令（**不真跑、不调付费接口**），核实分段计划、预计时长与估算及输入/失败码完整性；
  3. 仅在开发机与离线环境下验证，严禁触发云端计费请求。
- **开发机验证命令**：
  `.agents/skills/photo-remote-dev-box/scripts/rbox run "$PWD" -- .venv/bin/python -m pytest -q tests/test_avatar_videoretalk.py tests/test_avatar_http_oss.py`
- **完成条件**：数字人离线单测全过、零费用干跑 JSON 输出合法、零网络计费请求。

## 最终联调与盲审收尾（依赖 U1–U5 全部完成）
- 在开发机跑整套相关测试 + `scripts/check_repository_safety.py --base origin/main` + `bash scripts/check_runtime_contract.sh`。
- 新开只读线程做 `odw.py review` 盲审，确认无越界修改、无私人媒体或本机路径泄漏，汇报最终提交列表、测试退出码、替总控定的取舍与欠项（明确标注数字人本次不真跑、不调付费接口）。
