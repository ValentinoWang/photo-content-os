# Machine evidence

- Run ID: adapter
- Status: PASS
- Source identity: 473aebd83262a679461d6d7524d3959800c6b757
- Layer: machine/unit

## Execution

Recorded at: 2026-12-09T19:34:34.617800+00:00

## Command 1

```
python3 -c 'import yaml; a=yaml.safe_load(open(".harness/overlays/project-harness-adapter.yaml")); assert a["branches"]["integration"] == a["branches"]["release"] == "main"; assert len(a["acceptance"]["machine_only_paths"]) == 11; print("adapter: 11 paths, main/main PASS")'
```

Exit code: 0

```
adapter: 11 paths, main/main PASS
```
