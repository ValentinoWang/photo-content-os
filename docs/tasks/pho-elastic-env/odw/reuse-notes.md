# 查重记录

- 依赖准备入口：HE Core `lease_workspace.sh` 的 workspace_dependencies 已提供「DEP_DIRS + 项目 prep_remote.sh」约定，Personal_agent 在用；本项目按同一约定新增自己的 prep_remote.sh，不另造机制。
- requests：`scripts/avatar/videoretalk.py` 已直接 import，之前靠别的包顺带安装；这次只是把已有依赖写明，不引入新库。
- ffmpeg：沿用项目 `setup_remote.sh` 的 BtbN 静态版，只把失效的 9.0 换成 9.1。
