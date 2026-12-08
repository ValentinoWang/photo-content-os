<!-- drive-task-kind: unit -->

## 背景

第 4 波。前三波合入后，在授权子工作区仓根验证并生成基线。

## 单元

| 单元 | 文件 | 位置 | 改法 | 验证命令 | 完成条件 |
| --- | --- | --- | --- | --- | --- |
| U16 | `/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/quality/extreme-debt-baseline.json`（新建）、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/.harness/overlays/project-harness-adapter.yaml`、`/Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-24/残余清单.md`（新建） | 探针 online/cycles、改前路由、adapter.machine_only_paths | 根据探针按规则前两段聚合，算总数和 SHA-256。残余逐条列规则、path:line、理由及保留契约证据。仅登记基线路径。 | `/bin/bash -c 'unit_root=$(git rev-parse --show-toplevel) && cd "$unit_root" && '"'"'/Users/vsiyo/Desktop/创业项目/内容创作/production-desk/.venv/bin/python3'"'"' -B -c '"'"'import hashlib, json, re, subprocess, sys, tempfile; from pathlib import Path; import yaml; root=Path.cwd(); probe, script, base=map(str,sys.argv[1:4]); scratch=tempfile.TemporaryDirectory(prefix="photo-extreme-",dir="/tmp"); report=Path(scratch.name)/"findings.json"; subprocess.run([sys.executable,"-I",script,probe,str(root),str(report)],cwd=probe,check=True); live=json.loads(report.read_text()); counts=live["debtCounts"]; assert not live["cycles"] and all(counts.get(r,0)==0 for r in ("ARCH-12","REL-21","REL-22")), counts; rel23=[x for x in live["online"] if x["rule"].startswith("REL-23-")]; assert len(rel23)==5 and all(x["path"].startswith("evidence/") for x in rel23), rel23; old=json.loads(Path(sys.argv[4]).read_text()); key=lambda x:(x["rule"],x["path"],x["message"]); from collections import Counter; assert not Counter(map(key,live["online"]))-Counter(map(key,old["online"])), live["byRule"]; baseline=json.loads((root/"quality/extreme-debt-baseline.json").read_text()); digest=baseline.pop("sha256"); assert all(re.fullmatch(r"[A-Z]+-[0-9]+",r) and type(n) is int and n>0 for r,n in counts.items()), counts; assert baseline==dict(schema="extreme-debt-baseline/v1",project="photo-content-os",debtCounts=counts,totalDebt=sum(counts.values())); assert digest==hashlib.sha256(json.dumps(baseline,ensure_ascii=False,sort_keys=True,separators=(",", ":")).encode("utf-8")).hexdigest(); adapter=yaml.safe_load((root/".harness/overlays/project-harness-adapter.yaml").read_text()); assert adapter["acceptance"]["machine_only_paths"].count("quality/extreme-debt-baseline.json")==1; residual=(root/"docs/tasks/extreme-ratchet-24/残余清单.md").read_text(); assert all("{}:{}".format(x["path"],x["line"]) in residual for x in live["online"]), "残余清单缺当前点位"; from studio.api_contract import route_inventory; before=json.loads(subprocess.check_output(["git","show",base+":schemas/studio-openapi.json"],cwd=root)); methods={"get","post","put","patch","delete","head","options","trace"}; assert {(m.upper(),p) for p,v in before["paths"].items() for m in v if m.lower() in methods}=={(r["method"],r["path"]) for r in route_inventory()}; scratch.cleanup()'"'"' /Users/vsiyo/Desktop/Opensource_Tool/Harness_Engineering/agents-results/tmp/2026-12-07-extreme-ratchet-odw/probe /Users/vsiyo/Desktop/Opensource_Tool/Harness_Engineering/agents-results/tmp/2026-12-07-extreme-ratchet-odw/bin/full_findings.py e44101ed6fa957e00f01b95dcd5fa6e9ff8677bd /Users/vsiyo/.local/share/task-worktrees/production-desk-photo-extreme-ratchet-24/docs/tasks/extreme-ratchet-24/probe-findings-before.json && PYTHONDONTWRITEBYTECODE=1 HARNESS_TEST_LOCAL_REASON=photo-extreme-ratchet-24 /usr/bin/nice -n 10 '"'"'/Users/vsiyo/Desktop/创业项目/内容创作/production-desk/.venv/bin/python3'"'"' -m pytest "$unit_root/tests/test_desktop_openapi_route_sync.py" -q'` | 循环和 REL-21/22 清零，REL-23 余原 5 点，架构降幅达总控标准。逐点证据、schema、计数、摘要、路由集合、adapter 登记均通过。 |

- 目标层：small / medium

## 验收标准

本机串行验证，交回计数、退出码及一笔提交。写入限表内，集成清理归总控。

## 查重记录

- 新增依赖：无
- 新增公共函数：无

复用现有探针、路由核对测试和 adapter。

## 规则卡短表

| 触发场景 | 必须做到 | 会失败的反例 | 检查命令 |
| --- | --- | --- | --- |
| TEST-04 · 定点验证 | 本机串行、临时数据、保护现有断言 | 真素材验证或改断言抹掉回归 | 见上方唯一命令 |
| DEL-25 · 透传层清理 | 查全调用、重导出、注册和测试替身 | 删掉跨模块直接消费者 | 见上方唯一命令 |

## 固定规则

- 工作区主人是派你的会话 c3e71002-1207-4e55-9a02-7f4b2d8e0202，你是它派的执行方，不运行 claim、adopt，只在授权工作区与范围内提交，不动他人改动或进程。
- 测试/构建/服务在前台跑完拿真实退出码（管道启 pipefail），服务用完停掉；长输出只读 tail -40，源码先 rg -n --max-columns 300 定位（仅文件名用 rg -l）再读区间，不整份打印。
- 严禁整份读取 148KB 两份写代码规则卡或 >100KB 的体检/状态 JSON（前端体检用 `python3 -m nfd slice`，后端用 `python3 -m bflow slice`）；有规则卡短表就只按短表做。
- 验收首次失败最多改一次重跑；仍失败交回 tail -40、真实退出码与 git diff --stat。仅涉及改安全模型、稿外可见内容、用户签名/凭据、删数据或他人未提交改动时停下；其余小取舍按最简一致原则定并写进汇报「替总控定的」。
- rbox wait 返回 1 表示未跑完继续前台等；推集成分支只跑 pre-push 逐提交检查；结论标 A/B/C（A 附命令输出），完整细则按需查阅 `Core/skills/odw/references/worker-fixed-rules.md`。

## 总控覆盖（2026-12-07 续跑，与上文冲突时以本节为准）

记 HEP=`/Users/vsiyo/Desktop/Opensource_Tool/Harness_Engineering/agents-results/tmp/2026-12-07-extreme-ratchet-odw`，CHK=`/Users/vsiyo/.local/share/task-worktrees/planning-desk-pd-extreme-ratchet-24/docs/tasks/extreme-ratchet-24/odw/tools/check_baseline.py`（只读使用）。

1. **本机严禁跑任何 pytest、unittest、node 测试或构建，也不在本机跑探针**（硬红线）。上文「本机串行验证」作废。测试只用 `bash $HEP/bin/rtest.sh <子工作区> photo <测试文件…> -q`；探针只用 `bash $HEP/bin/rprobe.sh <子工作区> /tmp/xr24-u16.json`，在远端跑，约 30 秒。
2. **验证命令替换**：上文单元表里那条本机命令不要跑，改为三步：
   - ① 跑 rprobe.sh，得到 /tmp/xr24-u16.json。基线 debtCounts 取其中的 `debtCounts`，再显式加一项 `"ARCH-12": <cycles 数，应为 0>`。零值键要保留，上文「每个计数 >0」的断言作废。totalDebt 为各计数之和；sha256 = `hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()`。
   - ② `python3 $CHK <子工作区> /tmp/xr24-u16.json photo-content-os e44101ed6fa957e00f01b95dcd5fa6e9ff8677bd`
   - ③ `bash $HEP/bin/rtest.sh <子工作区> photo tests/test_desktop_openapi_route_sync.py -q`
   - 交回三步的输出和退出码。
3. 仍须满足：循环为 0；REL-21、REL-22 为 0；REL-23 只剩 evidence/ 下原有的 5 处（冻结）。比初盘新出现的 online 条目（例如拆文件后新增的 ARCH-15）不算失败，但必须在残余清单里写明来源单元和保留理由。
4. **残余清单格式**：findings 的 `online` 每一条写一行表格 `| 规则 | path:line | 处置 | 理由/证据 |`，可以用脚本生成。已逐条核对过的，引用各单元汇报的结论；没核对过的放进单独一节「未逐条核对（棘轮锁定）」，理由按 03-收敛稿.md 总控裁定最后一条写。
5. adapter 的 `acceptance.machine_only_paths` 只追加一行 `quality/extreme-debt-baseline.json`。基线、adapter 和残余清单放进同一笔提交，不要 push。
