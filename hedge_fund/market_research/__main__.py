"""First hosted milestone, by design without automatic trading or paid fallback."""
import argparse
from datetime import datetime,timezone
from pathlib import Path
import os
import json
from .engine import GeminiClient, ModelUnavailable, MAX_REPORT, run
from .seal import seal
from .simulation import run_simulation

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--mode",choices=["diagnostics","research"],default="diagnostics")
    p.add_argument("--free-only-confirmed",action="store_true")
    p.add_argument("--simulate",action="store_true",help="Include bounded paper-only historical replay")
    p.add_argument("--recipient",type=Path)
    p.add_argument("--output",type=Path)
    args=p.parse_args()
    provider=None
    if args.mode=="research":
        if not args.recipient and not args.output:
            p.error("A private delivery destination is required before any AI call")
        try:
            provider=GeminiClient(os.environ.get("GEMINI_API_KEY",""),args.free_only_confirmed)
        except ModelUnavailable as exc:
            p.error(str(exc))
    now=datetime.now(timezone.utc)
    report=run(now,provider)
    if args.simulate:
        report["simulation"]=run_simulation(now)
    if len(json.dumps(report,allow_nan=False).encode())>MAX_REPORT:
        p.error("Report too large")
    if args.output:
        # Local-only output, no default plaintext artifact.
        args.output.write_text(json.dumps(report,allow_nan=False,indent=2))
        args.output.chmod(0o600)
    if args.recipient:
        encoded=seal(report,args.recipient)
        # Chunk only ciphertext; no AI content, data, or secrets in public logs.
        chunks=[encoded[i:i+900] for i in range(0,len(encoded),900)]
        for i,c in enumerate(chunks):
            print(f"SEALED_REPORT {i+1}/{len(chunks)} {c}")
    print("RESEARCH_STATUS "+json.dumps({"simulation_state":report.get("simulation",{}).get("state"),"ai_failure_code":report.get("ai_failure_code"),"mode":report["mode"],"ai_calls":report["ai_calls"],"ai_status":report["ai_status"],
        "assets":{k:{"state":v["state"],"available_facts":len(v["facts"]),"ai_views":sum(x["metadata"]["method"]=="AI" for x in v["views"])} for k,v in report["assets"].items()}}))
if __name__=="__main__":
    main()
