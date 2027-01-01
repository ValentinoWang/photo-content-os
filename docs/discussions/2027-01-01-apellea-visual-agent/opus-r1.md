# Opus 第一轮（不是盲答：上一轮已经给过用户初步建议）

总结：值得吸收的是「模型交内容、程序出画面」，用在制作台直出镜头，但先量后改。手机选方案配图次之。过程可视化整套不做。

- **O1** 直出镜头现在每镜让模型写完整 HTML。证据：`~/Desktop/创业项目/内容创作/production-desk` 的 `origin/dev:scripts/direct_video/generate.py:1136-1144`，提示首句就是「只输出 JSON {"code": "完整 HTML"}」；重试时把旧代码整段带回，`:1311-1312`。把握：已核实。
- **O2** 真实镜头里有不少重复代码。`~/Desktop/照片筛选/testing/R131-hiatus-video-v4-render/assets/.photo-confirmed/*/shot.html` 共 11 镜，合计 73542 字符，单镜中位数 6790；在半数以上镜头里都出现的行，占每镜文字量中位数 39%。`~/Desktop/照片筛选/testing/R131-hiatus-video` 共 7 镜，单镜中位数 4833，占比 45%。把握：已核实（按整行相同统计；样本是 R131 的旧片，不一定是现行管线写的）。
- **O3** 建议分两级。甲：公共部分（页眉、字体标点、画布、进度条、逐帧辅助函数）收进固定外壳，模型只写这一镜独有的部分。乙：数字落地、前后对比、按步骤这类常见形态做成填数据的组件，模型只交 JSON，配不上的镜头照旧写代码。估计甲最多少写四成代码，乙才可能接近 Apellea 的幅度。把握：推断。
- **O4** 风险：组件化会让画面雷同。`origin/dev:scripts/direct_video/rules/shots.md` 要求相邻两句同一形态时换画法，并列了一批套路禁用项。所以不能全量替换，要有退路。把握：已核实（规则原文）；影响大小是推断。
- **O5** Apellea 的数字不能直接搬：它测的是讲解视频、低思考强度、由另一个模型答题，不评好不好看。证据：本目录 `material.md`。把握：已核实。
- **O6** lucida 是同一机制的可读实现：分类、专员产出图的数据、固定渲染、语法检查不过再修。证据：`/tmp/apellea-src/lucida/specialists.py:247-509`、`/tmp/apellea-src/lucida/orchestrator.py:1177-1184`。借结构，不装。把握：已核实。
- **O7** 手机选择题现在放不了图：服务端规定选项只能有 label 和 description 两个字段，多一个就拒收。证据：`~/Desktop/Opensource_Tool/Harness_Engineering/services/phone-reply/phone_reply_server.py:5597`。建议先不改协议，方案有画面差别时先出一页并排对比图，把路径写在问题里。把握：已核实；建议为推断。
- **O8** VibeTrace 的步骤图和分叉重来不做：它只接 OpenCode（`/tmp/apellea-src/VibeTrace/README.md` 安装一节），我们用 Claude Code 和 Codex。看图更快的实验结论可以当作 O7 的旁证，不能证明我们该做一套过程图。把握：已核实。
- **O9** 「动手前先放视频演示」不另做：前端已有先出可点设计稿再实现的流程（`~/Desktop/Opensource_Tool/Harness_Engineering/Core/harnesses/frontend-workflow.md`）。把握：已核实。

| 机制 | 放哪 | 本轮 | 第一步 | 看什么数字 |
|---|---|---|---|---|
| 公共外壳 | 制作台直出 | 做试验 | 同几镜新旧各写一遍 | 输出字符、耗时、检查通过率、并排看图 |
| 填数据组件 | 制作台直出 | 看试验再定 | 先挑一种形态 | 同上，另看雷同 |
| 选方案配图 | HE | 先改写法不改协议 | 下次有画面差别的选择题照做 | 是否一次选定 |
| 过程图、分叉 | — | 不做 | — | — |
