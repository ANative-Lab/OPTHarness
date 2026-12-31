from __future__ import annotations
import argparse, json, os, sys
from dataclasses import asdict
from pathlib import Path
from optharness.builder.manifest import load_harness, write_harness
from optharness.registry.mechanism_registry import MechanismRegistry
from optharness.algorithms import ALGORITHMS
from optharness.benchmarks import BENCHMARKS
from optharness.experiments import load_config, run_experiment, run_matrix
from optharness.models import OpenAICompatibleClient
from optharness.storage import Storage

def parser():
 p=argparse.ArgumentParser(prog="optharness",description="OPTHarness modular harness and RSI evaluation platform"); sub=p.add_subparsers(dest="command")
 sub.add_parser("algorithms").add_argument("action",choices=["list"])
 b=sub.add_parser("benchmarks"); b.add_argument("action",choices=["list","fetch"]); b.add_argument("name",nargs="?"); b.add_argument("--max-rows",type=int,default=None); b.add_argument("--split",default=None)
 sub.add_parser("models").add_argument("action",choices=["check"])
 export=sub.add_parser("export", help="Build a standalone Harness SDK wheel from one YAML")
 export.add_argument("--yaml", type=Path, required=True)
 export.add_argument("--name", required=True, help="Importable package name, e.g. coding_harness_sdk")
 export.add_argument("--version", default="1.0.0")
 export.add_argument("--output", type=Path, default=Path("dist/sdk"))
 c=sub.add_parser("compose", help="Select mechanisms for one task and write a Harness YAML")
 c.add_argument("--task", required=True)
 c.add_argument("--benchmark", choices=sorted(BENCHMARKS), required=True)
 c.add_argument("--output", type=Path, required=True)
 c.add_argument("--composer-model")
 c.add_argument("--strategy", choices=("discussion-v1", "preset-v1", "legacy", "repository-v1"),
                default="discussion-v1", help="Default: three proposals, three reviews and one main decision")
 c.add_argument("--show-discussion", action="store_true", help="Print design notes and final choice to stderr")
 e=sub.add_parser("experiment"); es=e.add_subparsers(dest="action"); r=es.add_parser("run"); r.add_argument("--config",default=None); r.add_argument("--algorithm",default=None); r.add_argument("--benchmark",default=None); r.add_argument("--mode",choices=["pilot","full"],default=None); r.add_argument("--data-source",choices=["fixture","public"],default=None); r.add_argument("--matrix",action="store_true"); es.add_parser("list"); s=es.add_parser("show"); s.add_argument("run_id"); st=es.add_parser("stop"); st.add_argument("run_id"); rs=es.add_parser("resume"); rs.add_argument("run_id")
 l=sub.add_parser("leaderboard"); l.add_argument("--benchmark",default=None); l.add_argument("--mode",choices=["pilot","full","custom"],default="pilot"); l.add_argument("--model",default=None); l.add_argument("--seed",type=int,default=None); l.add_argument("--sort",default="optimized_mean")
 x=sub.add_parser("results"); xs=x.add_subparsers(dest="action"); ex=xs.add_parser("export"); ex.add_argument("run_id"); ex.add_argument("--output",default=None); ex.add_argument("--format",choices=["json","csv","md"],default="json")
 w=sub.add_parser("web"); w.add_argument("--host",default="127.0.0.1"); w.add_argument("--port",type=int,default=8000)
 r.add_argument("--harness-yaml", type=Path, help="Use a fixed Harness YAML for every task")
 r.add_argument("--data-dir", help="Override the benchmark dataset root")
 return p

def main(argv=None):
 args=parser().parse_args(argv)
 if args.command=="export":
  from optharness.exporter import export_sdk
  try:
   print(export_sdk(args.yaml, name=args.name, version=args.version, output=args.output))
  except (ValueError, OSError, RuntimeError) as exc:
   print(str(exc), file=sys.stderr)
   return 2
  return 0
 if args.command=="compose":
  from optharness.core import Sample
  from optharness.composer import compose
  registry=MechanismRegistry.for_benchmark(args.benchmark)
  model=OpenAICompatibleClient(model=args.composer_model) if args.composer_model else None
  decision = {} if args.show_discussion else None
  config=compose(Sample("task",args.task,""),registry,model=model,strategy=args.strategy,decision=decision)
  write_harness(args.output,config,registry)
  if decision is not None:
   print(json.dumps(decision,ensure_ascii=False,indent=2),file=sys.stderr)
  print(args.output)
  return 0
 if args.command=="algorithms":
  print(json.dumps([{"name":k,"description":v().description} for k,v in ALGORITHMS.items()],ensure_ascii=False,indent=2)); return 0
 if args.command=="benchmarks":
  if args.action=="fetch":
   from optharness.benchmarks.fetch import fetch_public
   names=[args.name] if args.name else list(BENCHMARKS); print(json.dumps([fetch_public(n,max_rows=args.max_rows,split=args.split) for n in names],ensure_ascii=False,indent=2)); return 0
  print(json.dumps([v().manifest() for v in BENCHMARKS.values()],ensure_ascii=False,indent=2)); return 0
 if args.command=="models":
  print(json.dumps(OpenAICompatibleClient().check(),ensure_ascii=False,indent=2)); return 0
 if args.command=="experiment":
  db=Storage();
  if args.action=="run":
   cfg=load_config(args.config, {k:v for k,v in {"algorithm":args.algorithm,"benchmark":args.benchmark,"mode":args.mode,"data_source":args.data_source}.items() if v})
   if args.data_dir:
    cfg["data_dir"]=args.data_dir
   if args.harness_yaml:
    if args.matrix or cfg.get("out_harness") or cfg.get("harness_config") is not None:
     raise ValueError("--harness-yaml requires one benchmark without another fixed or external harness")
    registry=MechanismRegistry.for_benchmark(cfg["benchmark"])
    cfg["harness_config"]=asdict(load_harness(args.harness_yaml,registry))
   if args.matrix:
    results=run_matrix(cfg,list(ALGORITHMS),list(BENCHMARKS),db); print(json.dumps([{k:r.get(k) for k in ('run_id','algorithm','benchmark','status','optimized_score','error')} for r in results],ensure_ascii=False,indent=2))
   else: print(json.dumps(run_experiment(cfg,db),ensure_ascii=False,indent=2))
  elif args.action=="list": print(json.dumps(db.list(),ensure_ascii=False,indent=2))
  elif args.action=="show":
   row=db.get(args.run_id); print(json.dumps(row,ensure_ascii=False,indent=2) if row else "not found"); return 0 if row else 1
  elif args.action=="stop":
   import pathlib; pathlib.Path(f"runs/{args.run_id}.stop").touch(); print(json.dumps({"run_id":args.run_id,"requested":"stop"})); return 0
  elif args.action=="resume":
   row=db.get(args.run_id)
   if not row: print("not found"); return 1
   if row.get("status") not in ("failed","stopped","cancelled"): print("only failed, stopped or cancelled experiments can resume",file=sys.stderr); return 2
   cfg=row["config"] if isinstance(row["config"],dict) else json.loads(row["config"]); cfg.pop("stop_file",None); db.reactivate(args.run_id)
   import pathlib; pathlib.Path(f"runs/{args.run_id}.stop").unlink(missing_ok=True)
   print(json.dumps(run_experiment(cfg,db,args.run_id),ensure_ascii=False,indent=2)); return 0
  return 0
 if args.command=="leaderboard": print(json.dumps(Storage().leaderboard(args.benchmark,args.mode,args.model,args.seed,sort=args.sort),ensure_ascii=False,indent=2)); return 0
 if args.command=="results" and args.action=="export":
  row=Storage().get(args.run_id)
  if not row: print("not found",file=sys.stderr); return 1
  output=args.output or f"runs/{args.run_id}.export.{args.format}"
  if args.format=="json": content=json.dumps(row,ensure_ascii=False,indent=2)
  elif args.format=="csv":
   import csv,io; result=row.get("result") or {}; fields=["algorithm","benchmark","mode","baseline_score","optimized_score","delta","total_tasks","completed_tasks","runtime_seconds"]; buf=io.StringIO(); w=csv.DictWriter(buf,fieldnames=fields); w.writeheader(); w.writerow({k:(result.get(k) if k in result else row.get(k)) for k in fields}); content=buf.getvalue()
  else:
   result=row.get("result") or {}; content="| Algorithm | Benchmark | Mode | Baseline | Optimized | Delta | Tasks | Runtime |\n|---|---|---|---:|---:|---:|---:|---:|\n"+f"| {result.get('algorithm')} | {result.get('benchmark')} | {result.get('mode')} | {result.get('baseline_score')} | {result.get('optimized_score')} | {result.get('delta')} | {result.get('completed_tasks')}/{result.get('total_tasks')} | {result.get('runtime_seconds')} |\n"
  open(output,"w",encoding="utf-8").write(content); print(output); return 0
 if args.command=="web":
  from optharness.api.app import serve; serve(args.host,args.port); return 0
 parser().print_help(); return 1
if __name__=="__main__": raise SystemExit(main())
