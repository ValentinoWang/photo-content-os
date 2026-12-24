# Machine evidence

- Run ID: ignore3
- Status: PASS
- Source identity: bf12f17decfc9424c40851a1cb8eaf0a80d69767
- Layer: machine/unit

## Execution

Recorded at: 2026-12-09T19:38:11.604128+00:00

## Command 1

```
python3 -c 'import subprocess; yes=["private.mp4","private.mov","private.m4a","private.mp3","private.wav","private.docx","private.doc","private.zip","docs/tasks/a/runs/log.jsonl"]; no=["scripts/direct_video/recipe_samples/example/test.mp4","scripts/direct_video/style_library/example/test.mp4"]; results=[subprocess.run(["git","check-ignore","--no-index","-q",p]).returncode for p in yes+no]; assert results == [0]*len(yes)+[1]*len(no), results; print("9 ignored, 2 business samples allowed")'
```

Exit code: 0

```
9 ignored, 2 business samples allowed
```
