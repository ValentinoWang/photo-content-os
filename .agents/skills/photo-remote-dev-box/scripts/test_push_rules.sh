#!/usr/bin/env bash
# 在开发机的临时仓库检查代码清单，素材命令用隔离的临时目录模拟远端。
# 在临时 git 仓库里造现场，RBOX_LOCAL_ROOT 指过去，用 rbox list 取清单。
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); fail=0
T=$(cd "$(mktemp -d)" && pwd -P); trap 'rm -rf "$T"' EXIT
R="$T/仓库"; mkdir -p "$R" && cd "$R" && git init -q
printf '*.jpg\n*.mp4\n.env\n.tools/\n' > .gitignore
mkdir -p scripts evidence/2026-09-01/ui agents-results/x studio .codex sub/.claude-account2 docs .tools/browsers
for f in scripts/a.py studio/s.js docs/说明.md evidence/2026-09-01/ui/page.html evidence/2026-09-01/ui/other.txt agents-results/x/r.md \
         .env .env.local studio/x.local.json key.pem id.key .codex/auth.json sub/.claude-account2/.credentials.json auth.json \
         photo.jpg clip.mp4 .tools/browsers/b; do echo x > "$f"; done
echo x > evidence/2026-09-01/ui/private.jpg
git add -A; git add -f evidence agents-results; git -c user.name=selftest -c user.email=selftest@example.invalid commit -qm init
echo y > scripts/新文件.py   # 未跟踪、未忽略：要推
list() { RBOX_LOCAL_ROOT="$R" "$@" "$here/rbox" list "$R"; }
out=$(list env)
want() { grep -qxF "$1" <<<"$out" || { echo "应推而没推：$1"; fail=1; }; }
deny() { grep -qxF "$1" <<<"$out" && { echo "不该推却推了：$1"; fail=1; }; return 0; }
for f in scripts/a.py studio/s.js docs/说明.md scripts/新文件.py .gitignore; do want "$f"; done
for f in evidence/2026-09-01/ui/page.html agents-results/x/r.md .env .env.local studio/x.local.json key.pem id.key \
         .codex/auth.json sub/.claude-account2/.credentials.json auth.json photo.jpg clip.mp4 .tools/browsers/b; do deny "$f"; done
out=$(list env RBOX_WITH=evidence/2026-09-01/ui)
want evidence/2026-09-01/ui/page.html; want evidence/2026-09-01/ui/other.txt; deny agents-results/x/r.md
deny evidence/2026-09-01/ui/private.jpg; deny photo.jpg
# 只认仓库和 photo-content-os 的任务 worktree，别的路径一律拒
RBOX_LOCAL_ROOT="$R" "$here/rbox" list /tmp >/dev/null 2>&1 && { echo "仓库外的路径应被拒"; fail=1; }

# 只让模拟 SSH 接收测试目录内的操作，保留命令本身的路径检查和退出码。
mkdir -p "$T/bin" "$T/tasks/test-A" "$T/tasks/test-AB"
echo keep > "$T/tasks/test-AB/photo.jpg"
ln -s "$T/tasks/test-AB" "$T/tasks/link"
cat > "$T/bin/ssh" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
cmd=${!#}
echo called >> "$FAKE_ROOT/calls"
[[ $cmd == *"/root/media-root/tasks/"* ]] || exit 3
cmd=${cmd//\/root\/media-root\/tasks\//$FAKE_ROOT/tasks/}
bash -euo pipefail -c "$cmd"
SH
chmod +x "$T/bin/ssh"
media() {
  PATH="$T/bin:$PATH" FAKE_ROOT="$T" RBOX_HOST=selftest.invalid RBOX_PORT=22 "$here/rbox" "$@"
}
for bad in '' '.' '..' '../other' 'a/b' 'a b' 'a_b' 'a;exit' '任务'; do
  for op in media-push media-clean; do
    args=("$bad")
    if [ "$op" = media-push ]; then args+=(photo.jpg); fi
    rc=0
    media "$op" "${args[@]}" > "$T/result" 2>&1 || rc=$?
    if [ "$rc" != 2 ] || ! grep -q '任务名只能' "$T/result" || [ -e "$T/calls" ]; then
      echo "$op 未拒绝坏任务名 [$bad]"; fail=1
    fi
  done
done
if media media-clean link; then echo "清理不应跟随软链接"; fail=1; fi
media media-clean test-A
if [ -e "$T/tasks/test-A" ] || [ ! -L "$T/tasks/link" ] || ! grep -qx keep "$T/tasks/test-AB/photo.jpg"; then
  echo '清理范围不对'; fail=1
fi
[ $fail = 0 ] && echo "rbox 推送清单自测全过" || exit 1
