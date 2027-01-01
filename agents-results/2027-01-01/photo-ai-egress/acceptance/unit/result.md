# Machine evidence

- Run ID: ai-egress-20270101
- Status: PASS
- Source identity: e55e44728963b1e7bc28ac8cca479cb72d0299d3
- Layer: machine/unit

## Execution

Recorded at: 2027-01-01T21:04:36.088833+00:00

## Command 1

```
ssh he-dev 'set -e; cd /tmp/ai-egress-e55e44728963.65jmNtMr; export BFLOW_TOOLS_BIN=/root/harness-tools/he-venv/bin; sha256sum .harness/overlays/project-harness-adapter.yaml; /Users/vsiyo/Desktop/Opensource_Tool/Harness_Engineering/.venv/bin/python - <<'"'"'PY'"'"'
from pathlib import Path
import json, tempfile, subprocess, shutil, yaml, sys
gate = Path("/Users/vsiyo")/"Desktop/Opensource_Tool/Harness_Engineering/Core/scripts/quality/check_security_baseline.py"
ad=Path(".harness/overlays/project-harness-adapter.yaml")
entries=yaml.safe_load(ad.read_text())["ai_egress"]["gateways"]
owners=[row["gateway"] for row in entries]
root=Path(entries[0]["runtime_root"])
def check(d, paths, status, count):
    run=subprocess.run([sys.executable,str(gate),"--project-root",str(d),"--files",*map(str,paths),"--strict","--json"],capture_output=True,text=True)
    assert run.returncode==status,(run.returncode,run.stdout,run.stderr)
    info=json.loads(run.stdout)
    assert info["mode"]=="enforce" and info["blocking_count"]==count,info
    print(", ".join(map(str,paths)), "exit",status,"blocking",count)
    return info["findings"]
assert not check(".",owners,0,0)
with tempfile.TemporaryDirectory() as tmp:
    d=Path(tmp)
    (d/ad).parent.mkdir(parents=True)
    shutil.copyfile(ad,d/ad)
    def write(name,body):
        path=d/name
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(body+"\n")
    send="result = client.responses.create(model=model, input=message)"
    for owner in owners:
        write(owner,send)
    assert not check(d,owners,0,0)
    bad=root/"feature.py"
    write(bad,send)
    hits=check(d,[bad],1,1)
    assert len(hits)==1 and "egress" in str(hits[0]) and str(bad) in str(hits[0]),hits
    write(bad,"result = gateway.generate(message)")
    assert not check(d,[bad],0,0)
PY'
```

Execution target: he-dev

Exit code: 0

```
72aa3ac04e72104286f9e22b966e0b938e97ed0fe85d0cd171822fb4d404638b  .harness/overlays/project-harness-adapter.yaml
scripts/llm.py, scripts/intake/photo_viewers.py, scripts/pipeline/transcribe_audio.py, scripts/avatar/videoretalk.py, scripts/music_library/sources/ai_generate.py exit 0 blocking 0
scripts/llm.py, scripts/intake/photo_viewers.py, scripts/pipeline/transcribe_audio.py, scripts/avatar/videoretalk.py, scripts/music_library/sources/ai_generate.py exit 0 blocking 0
scripts/feature.py exit 1 blocking 1
scripts/feature.py exit 0 blocking 0
```
