# Machine evidence

- Run ID: merge-verify
- Status: PASS
- Source identity: 38d5f94d69a413bbd687c083a7d6663e0361f8ef
- Layer: machine/unit

## Execution

Recorded at: 2026-12-08T07:18:29.206549+00:00

## Command 1

```
ssh he-dev 'cd /root/xr24-verify/merge-photo && /root/harness-tools/he-venv312/bin/python3 /root/xr24-verify/_he_core/Core/scripts/quality/extreme_harness.py ratchet-check --project-root /root/xr24-verify/merge-photo --json && /root/harness-tools/he-venv312/bin/python3 -m pytest tests/test_atomic_write_leaf.py tests/test_atomic_report_writers.py -v'
```

Execution target: he-dev

Exit code: 0

```
{
  "debtCounts": {
    "ARCH-10-premature-generic": 0,
    "ARCH-10-single-impl-abstraction": 0,
    "ARCH-12-circular-dependency": 0,
    "ARCH-13-boolean-state-explosion": 0,
    "ARCH-13-stringly-typed-state": 0,
    "ARCH-13-unguarded-nullable-pair": 0,
    "ARCH-15-passthrough-layer": 0,
    "PERF-02-loop-fetchall": 0,
    "PERF-03-blocking-in-async": 0,
    "PERF-07-loop-invariant-call": 0,
    "REL-21-silent-except-pass": 0,
    "REL-21-unreadable-masquerading-empty": 0,
    "REL-22-jsonl-splitlines": 0,
    "REL-22-naive-datetime-now": 0,
    "REL-23-non-atomic-state-write": 0,
    "REL-23-sql-fstring-interpolation": 0,
    "REL-23-subprocess-shell-true": 0,
    "REL-23-unsafe-pickle": 0,
    "SCAN-01-unparsed-source": 0
  },
  "baselineCounts": {
    "ARCH-10-premature-generic": 0,
    "ARCH-10-single-impl-abstraction": 0,
    "ARCH-12-circular-dependency": 0,
    "ARCH-13-boolean-state-explosion": 0,
    "ARCH-13-stringly-typed-state": 0,
    "ARCH-13-unguarded-nullable-pair": 0,
    "ARCH-15-passthrough-layer": 0,
    "PERF-02-loop-fetchall": 0,
    "PERF-03-blocking-in-async": 0,
    "PERF-07-loop-invariant-call": 0,
    "REL-21-silent-except-pass": 0,
    "REL-21-unreadable-masquerading-empty": 0,
    "REL-22-jsonl-splitlines": 0,
    "REL-22-naive-datetime-now": 0,
    "REL-23-non-atomic-state-write": 0,
    "REL-23-sql-fstring-interpolation": 0,
    "REL-23-subprocess-shell-true": 0,
    "REL-23-unsafe-pickle": 0,
    "SCAN-01-unparsed-source": 0
  },
  "increases": {},
  "decreases": {},
  "paths": {}
}
============================= test session starts ==============================
platform linux -- Python 3.12.3, pytest-9.2.0, pluggy-1.7.0 -- /root/harness-tools/he-venv312/bin/python3
cachedir: .pytest_cache
rootdir: /root/xr24-verify/merge-photo
collecting ... collected 10 items

tests/test_atomic_write_leaf.py::test_isolated_without_yaml PASSED       [ 10%]
tests/test_atomic_write_leaf.py::test_default_replaces_symlink_without_changing_target PASSED [ 20%]
tests/test_atomic_write_leaf.py::test_replace_failure_cleans_temp PASSED [ 30%]
tests/test_atomic_write_leaf.py::test_concurrent_writes_use_distinct_temps PASSED [ 40%]
tests/test_atomic_write_leaf.py::test_json_failure_keeps_temp[options0-name.tmp] PASSED [ 50%]
tests/test_atomic_write_leaf.py::test_json_failure_keeps_temp[options1-.name.tmp] PASSED [ 60%]
tests/test_atomic_report_writers.py::test_gallery_reports_follow_links_and_preserve_modes PASSED [ 70%]
tests/test_atomic_report_writers.py::test_gallery_report_replace_failure_preserves_old_file PASSED [ 80%]
tests/test_atomic_report_writers.py::test_design_report_and_exit_status_with_subprocess_stub PASSED [ 90%]
tests/test_atomic_report_writers.py::test_sync_inventory_preserves_format PASSED [100%]

============================== 10 passed in 0.43s ==============================
```
