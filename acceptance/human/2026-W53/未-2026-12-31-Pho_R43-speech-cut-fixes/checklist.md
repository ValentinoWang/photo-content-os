# 人工验收清单：2026-12-31-Pho_R43-speech-cut-fixes

- 任务编号：2026-12-31-Pho_R43-speech-cut-fixes
- 人工验收绑定：acceptance/human/2026-W53/2026-12-31-Pho_R43-speech-cut-fixes/binding.md
- 验收合同：agents-results/2026-12-31/2026-12-31-Pho_R43-speech-cut-fixes/acceptance-contract.md
- 合同版本：1
- 清单状态：已批准
- 清单可独立执行版本：1
- 所需人工角色：产品负责人
- 清单负责人：制作台交付组
- 批准证据：按需求卡 2026-12-31-Pho_R43-speech-cut-fixes（提交 d16315c6c6c75a4c14cc338e9572d2f812efeffe）定稿，原话见需求卡 raw_request，沿用 H-01 和 H-02。
- 执行结果：acceptance/human/2026-W53/2026-12-31-Pho_R43-speech-cut-fixes/runs/<run-id>/result.md

## H-01

- 验收步骤：
  1. 打开制作台，进一个剪好初版、有「讲错了重说」的口播项目，点到「精修」这一步。
  2. 在「要你听一下的」里，点那一行的「用第一遍」，等重剪完。
  3. 从那一句前面开始播放。
- 预期表现：那一句只播一遍，是第一遍的声音；「听两遍」里「当前留着」标在第一遍上。

## H-02

- 验收步骤：
  1. 在同一页点「去精修」，用 Concat 打开工程。
  2. 找一句带数字的话，看字幕。
- 预期表现：字幕一行不超过 14 个汉字宽，像「8.1」「13×17」这样的数字没有断成两行；片段都在同一条视频轨上。
