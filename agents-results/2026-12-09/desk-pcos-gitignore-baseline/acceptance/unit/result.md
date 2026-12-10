# Machine evidence

- Run ID: final
- Status: PASS
- Source identity: 3d360bd34c8b1f0f2956524e25828de27597ce18
- Layer: machine/unit

## Execution

Recorded at: 2026-12-10T02:34:13.988080+00:00

## Command 1

```
python3 -c "import sys; sys.path.insert(0, '/Users/vsiyo/Desktop/Opensource_Tool/Harness_Engineering/Core/skills/task-worktree/scripts'); import project_contract as p; from pathlib import Path; f = p.check_gitignore_baseline(Path('.'), []); [print(x) for x in f]; print('gitignore baseline: 11 must-ignore + 6 must-keep samples, findings=%d' % len(f)); sys.exit(1 if f else 0)"
```

Exit code: 0

```
gitignore baseline: 11 must-ignore + 6 must-keep samples, findings=0
```

## Command 2

```
git check-ignore -v --no-index agents-results/2026-01-01/x/run.log docs/tasks/demo/odw/run.jsonl docs/tasks/demo/run.jsonl.1 acceptance/requests/demo/.request.lock media/demo.mp4 media/demo.zip
```

Exit code: 0

```
.gitignore:132:/agents-results/	agents-results/2026-01-01/x/run.log
.gitignore:133:docs/tasks/**/*.jsonl	docs/tasks/demo/odw/run.jsonl
.gitignore:134:docs/tasks/**/*.jsonl.*	docs/tasks/demo/run.jsonl.1
.gitignore:135:acceptance/requests/**/.request.lock	acceptance/requests/demo/.request.lock
.gitignore:137:*.mp4	media/demo.mp4
.gitignore:142:*.zip	media/demo.zip
```
