建议吸收三个机制：Apellea 的看图选方案、VibeTrace 的定位到具体步骤再修改、lucida 的先核实数据再画图。制作台直出值得改，但先试一种双柱对比镜头，保留其他镜头的自由创作能力。暂不建常驻视觉智能体。

## G1　直出有优化空间，不能照搬 Apellea 的提速倍数

**结论与把握（已核实）**　Apellea 自报生成耗时从 321 秒降到 28 秒，但答题正确率从 97.5% 降至 93.8%。实验只有五段视频，原始结果未核实。

制作台有历史实测可参考。2026 年 10 月七镜那次，首次写代码中位数 114.330 秒，首次渲染中位数 58.156 秒，全部写完并渲染用 495.902 秒。仅把第三镜数字放大就花了 70.604 秒。

**证据**

- `~/Desktop/创业项目/内容创作/production-desk/docs/discussions/2027-01-01-apellea-visual-agent/material.md:3-10`
- `~/Desktop/创业项目/内容创作/production-desk/docs/tasks/R276-direct-video-opus/REPORT-B.md:3,7-9,74-96`
- `~/Desktop/创业项目/内容创作/production-desk/scripts/direct_video/generate.py:867-875,952-978,998-1010,1136-1143,1283-1326`

**建议**　先统计最近十条口播的适用镜头比例。沿用已有计时记录，比较整批耗时（墙钟时间 Wall-clock time，并行工作的重叠时间只算一次）。当前版本实际收益未核实。

**估计**　半天整理基线，无需新增监控服务。

## G2　让模型写内容，程序负责画双柱图

**结论与把握（已核实）**　lucida 要求区分原文数字、可推导数字和编造数字，单数据点图表可降为文字。前者属于模型提示，不能当成程序已经验证。

制作台已有双柱样张，但 50%、25%、柱高和动画时刻写在代码里。现有数字检查先删除脚本再检查文字，因此不能证明动画最终显示的数字正确。

**证据**

- `/tmp/apellea-src/lucida/specialists.py:600-616`
- `/tmp/apellea-src/lucida/orchestrator.py:646-652,816-827`
- `~/Desktop/创业项目/内容创作/production-desk/scripts/direct_video/style_library/dataviz.html:29-47,83-102`
- `~/Desktop/创业项目/内容创作/production-desk/scripts/direct_video/lint.py:37-39,213-215`
- `~/Desktop/创业项目/内容创作/production-desk/scripts/direct_video/rules/shots.md:6-13,20-21`

**建议**　在 `write_shot` 试一条支路。仅接明确要求对比、同口径、两个百分比均有原文依据的竖屏镜头。模型返回标签、数字、出处、强调对象，程序核对后生成现有 HTML（声明式渲染 Declarative Rendering，数据决定画面，绘制代码固定复用）。柱高和读数共用数值，按实测时长排动作。

缺依据不补数。创意开场、机制图解、运镜、宣传片继续原路。先不做通用镜头语言，也不增加一次模型分类调用。

**估计**　1～2 人日，新增一个生成模块、一个测试文件。目标是每个命中镜头少等 30 秒，整片收益取决于命中率。

## G3　暂停在哪里，就从哪里提修改

**结论与把握（已核实）**　VibeTrace 分叉时保存来源会话和具体动作位置。制作台已经能根据播放时间找到镜头，也有父版本记录，但点镜头打开修改时会跳回镜头开头。

**证据**

- `/tmp/apellea-src/VibeTrace/src/App.tsx:2698-2719`
- `~/Desktop/创业项目/内容创作/production-desk/studio/static/pages/direct.js:283-291,935-939,1329-1350`
- `~/Desktop/创业项目/内容创作/production-desk/scripts/direct_video/revisions.py:108-121,145-154`

**建议**　暂停后提供「改这里」，保留镜内时间、镜号和当前版本，自动填进修改意见。版本变化后重新定位。复用现有重写和回退，不建会话分叉系统。

**估计**　1 人日，目标每次少一次重新拖动查找。

## G4　手机看图选方向，先不改消息协议

**结论与把握（已核实）**　Harness 已有设计方向对比、手机网页包和待回复分组。选择题的选项严格限定为标签和说明，直接增加图片字段会被拒绝。

**证据**

- `~/Desktop/Opensource_Tool/Harness_Engineering/Core/harnesses/frontend-workflow.md:24,44`
- `~/Desktop/Opensource_Tool/Harness_Engineering/services/phone-reply/page/app.js:1969,2564-2572,2650`
- `~/Desktop/Opensource_Tool/Harness_Engineering/services/phone-reply/phone_reply_server.py:5593-5597`

**建议**　已有设计方向时，先在对话里交一张 390 宽单列对比页，再发同编号选择题。每个方向只展示关键差异和代价。普通文字决策照旧。暂不做实时画屏、多任务视频墙和自动改写技能，日收益没有依据。

**估计**　半天调整出稿流程，目标减少两成拍板时间。

本次只读，制作台按 `origin/dev@b45b1743` 核证。制作台 main 和 Harness dev 均有既存未提交改动，本次未修改、未调用收费接口。

## 本轮取舍

以下数字均为建议试验门槛，未达标就撤掉对应试验。

| 机制 | 放哪 | 本轮做不做 | 第一步 | 用什么数字判断 |
|---|---|---|---|---|
| 内容与绘制分离 | 制作台直出 | 有条件做 | 抽十片统计，再做双柱图 | 至少三片适用，五批同稿对照整批提速≥15% |
| 数据依据核对 | 双柱生成模块 | 做 | 核对原文和末帧 | 20 镜数字错误为零，盲测理解率不降 |
| 暂停定位修改 | 制作台成片播放器 | 做 | 沿用单镜修改 | 20 次定位无错镜，耗时中位数降≥30% |
| 看图选方案 | Harness 设计稿与手机选择题 | 做 | 复用对比页 | 各十次图文与纯文字决策，中位耗时降≥20%，反悔率不升 |
| 常驻视觉智能体 | 暂无 | 不做 | 记录实际需求 | 日收益达到 5 元再评估 |