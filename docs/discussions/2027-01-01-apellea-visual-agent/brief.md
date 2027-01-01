# 问题卡：Apellea、VibeTrace、lucida 里哪些值得吸收进我们的项目

用户原话：「你先别管 license 的问题，然后那个这个可以寄到我们的开元仓库里面，然后有意义的东西和 6.3A 讨论之后可以吸收到我们的项目里面」

## 要回答的问题

1. 三个来源里，哪些机制值得吸收，各放进哪个项目、哪个位置？哪些不做，为什么？
2. 值得做的，第一步最小做到什么程度，用什么实测判断留下还是撤掉？
3. 制作台直出镜头的生成方式要不要改？要改，改哪些镜头、怎么改；不改，理由是什么？

## 事实背景

- 制作台根目录 `~/Desktop/创业项目/内容创作/production-desk`，集成线是 `origin/dev`（b45b1743），主检出停在 main，代码以 `git show origin/dev:<路径>` 为准。
- 直出镜头在 `scripts/direct_video/generate.py`：每镜调用一次模型，返回 `{"code": "完整 HTML"}`，检查不过重试一次，再逐帧渲染；规则在 `scripts/direct_video/rules/shots.md`。
- 镜头手法在 `scripts/direct_video/shot_recipes/`（索引 175 条）、改写样张在 `recipe_samples/`、成片模板在 `film_templates/`。模型和档位在 `constants.py`。
- 本机没找到真实出片的逐镜计时记录（`metrics.json`）。
- Harness 根目录 `~/Desktop/Opensource_Tool/Harness_Engineering`：手机选择题在 `tools/console/phone_ask_hook.py` 与 `services/phone-reply/`；讲解页技能在 `Core/skills/explain-it/`；设计稿流程在 `Core/harnesses/frontend-workflow.md`。
- 用户多数时候在手机上看回复和拍板，同时开着多个会话。

## 约束

- 许可证这次不讨论。不讨论安装 Apellea。
- 真调按量收费接口要报价；单次低于 10 元不用问。
- 剪映线路停止维护；主力编辑器是 Concat。
- 规模小的收益不建常驻子系统；每天收益不到 5 元或没有数字的，新增文件最多 2 个。

## 证据在哪

- 视频内容：本目录 `material.md`
- 源码：`/tmp/apellea-src/VibeTrace`（3ac3572）、`/tmp/apellea-src/lucida`（2b9434c），不要运行它们的代码
- 上面两个仓库里的文件

## 输出格式

先写三句以内的总结，再写编号论点。每条：结论、证据（全路径:行号或网址）、把握（已核实/推断/猜测）、建议；收益和工作量标「估计」。最后给一张表：机制、放哪、本轮做不做、第一步、用什么数字判断。总长不超过 2500 字。

模式：讨论，质询一轮，再综合、异议、定稿。
