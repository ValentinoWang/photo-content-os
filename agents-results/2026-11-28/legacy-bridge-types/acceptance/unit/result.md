# Machine evidence

- Run ID: legacy-bridge-types-unit
- Status: PASS
- Source identity: 705217cdfcd5bae52affdf5492b839709e8614e4
- Layer: machine/unit

## Execution

Recorded at: 2026-11-29T04:53:42.314766+00:00

## Command 1

```
/Users/vsiyo/Desktop/创业项目/内容创作/production-desk/.agents/skills/photo-remote-dev-box/scripts/rbox run /Users/vsiyo/.local/share/task-worktrees/production-desk-legacy-cleanup -- /Users/vsiyo/.local/share/task-worktrees/production-desk-legacy-cleanup/.venv/bin/python -m pytest -q tests/test_upstream_identity.py tests/test_p1a_first_project_snapshot.py tests/test_wave6_bridge_contracts.py
```

Exit code: 0

```
rsync: unrecognized option `--ignore-missing-args'
usage: rsync [-0468BCDEFHIKLOPRSTWVabcdghiklnopqrtuvxyz] [-e program]
	[-f filter] [--8-bit-output] [--address=sourceaddr] [--append]
	[--backup-dir=dir] [--bwlimit=limit] [--cache | --no-cache]
	[--checksum-seed=NUM] [--chmod=mode] [--compare-dest=dir] [--compress]
	[--compress-level=NUM] [--contimeout] [--copy-dest=dir]
	[--copy-unsafe-links] [--del]
	[--delete-after | --delete-before | --delete-delay | --delete-during]
	[--delete-excluded] [--delay-updates] [--dirs] [--no-dirs]
	[--existing] [--exclude=pattern] [--exclude-from=file] [--executability]
	[--extended-attributes]
	[--existing] [--files-from=filespec] [--force] [--ignore-errors]
	[--ignore-existing] [--ignore-non-existing] [--include=pattern]
	[--include-from=file] [--inplace] [--itemize-changes]
	[--keep-dirlinks] [--link-dest=dir] [--list-only]
	[--max-delete=NUM] [--max-size=SIZE] [--min-size=SIZE]
	[--modify-window=sec] [--no-implied-dirs] [--no-motd] [--numeric-ids]
	[--out-format=FMT] [--partial] [--partial-dir] [--password-file=pwfile]
	[--port=portnumber] [--progress] [--protocol=NUM] [--prune-empty-dirs]
	[--read-batch=file] [--remove-source-files] [--rsync-path=program]
	[--safe-links] [--size-only] [--sockopts=sockopts] [--specials]
	[--stats] [--suffix] [--super] [--timeout=seconds]
	[--only-write-batch=file | --write-batch=file]
	source ... directory
[rbox] 提交 705217cdf 不在开发机上，推过去（走单独的连接；10-27 第一次推整个历史 183 个提交只用了 3 秒）
[rbox] 推提交用了 1 秒
[rbox] 推送 2756 个文件，4 秒
.................                                                    [100%]
17 passed, 4 subtests passed in 0.45s
[rbox] 退出码 0，完整日志 /root/.prbox/run-235340-79642.log
```
