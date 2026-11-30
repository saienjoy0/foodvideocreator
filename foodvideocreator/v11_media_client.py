"""Client for private encrypted remote stage00. No local Gemini SDK required.

The connector or an authenticated gh client must transport the ciphertext
files. The local key and original media remain in the private workspace.
"""
from __future__ import annotations
import argparse
import base64
import json
from pathlib import Path
from .v11_media_transport import INPUT_MAX,OUTPUT_MAX,pack,unpack,seal_input,open_output
from .v11_voice_transport import write_private
from .preprocess_gate import sha,mechanical,semantic_errors

EXTENSIONS={".mp4",".mov",".mkv",".webm",".avi",".m4v"}

def prepare(sources,session,job,run_id,head_sha,root,*,authorized=False):
    if not authorized:raise RuntimeError("AUTHORIZED_MEDIA_REQUIRED")
    root=Path(root).resolve();root.mkdir(parents=True,exist_ok=True,mode=0o700)
    if any((root/n).exists() for n in ("request.key","client.json","header.json")):raise RuntimeError("MEDIA_SESSION_ALREADY_PREPARED")
    files={}
    for i,p in enumerate(sources):
        p=Path(p).resolve()
        if p.suffix.lower() not in EXTENSIONS or not p.is_file():raise ValueError("MEDIA_SOURCE_REQUIRED")
        files[f"source_{i:03d}{p.suffix.lower()}"]=p
    if not files:raise ValueError("MEDIA_SOURCE_REQUIRED")
    meta={"operation":"stage00","authorized":True,"sources":list(files)}
    data=pack(files,meta,INPUT_MAX)
    header,chunks,key=seal_input(data,session,job,run_id,head_sha)
    record={"job":job,"run_id":str(run_id),"head_sha":head_sha,
            "sources":{n:{"path":str(p),"sha256":sha(p),"size":p.stat().st_size} for n,p in files.items()}}
    write_private(root/"request.key",key)
    write_private(root/"client.json",json.dumps(record).encode())
    for i,chunk in enumerate(chunks):write_private(root/f"part_{i:04d}.b64",base64.b64encode(chunk))
    write_private(root/"header.json",json.dumps(header).encode())
    return {"job":job,"chunks":len(chunks),"ciphertext_bytes":sum(map(len,chunks))}

def restore(result,root):
    root=Path(root).resolve();record=json.loads((root/"client.json").read_text())
    data=open_output(Path(result).read_bytes(),record["job"],(root/"request.key").read_bytes())
    target=root/"result"
    m=unpack(data,target,OUTPUT_MAX);meta=m["metadata"]
    if meta.get("operation")!="stage00":raise RuntimeError("MEDIA_RESULT_OPERATION_MISMATCH")
    expected={n:{k:p[k] for k in ("sha256","size")} for n,p in record["sources"].items()}
    if meta.get("input_files")!=expected:raise RuntimeError("MEDIA_RESULT_INPUT_MISMATCH")
    for p in record["sources"].values():
        if sha(p["path"])!=p["sha256"]:raise RuntimeError("MEDIA_ORIGINAL_CHANGED")
    state=json.loads((target/"state.json").read_text())
    def rebase(v):
        if isinstance(v,str):
            if v.startswith("input/"):
                return record["sources"][v[6:]]["path"]
            if v.startswith("work/"):
                p=(target/v).resolve()
                if not p.is_relative_to(target):raise RuntimeError("MEDIA_RESULT_PATH_INVALID")
                return str(p)
            return v
        if isinstance(v,list):return [rebase(x) for x in v]
        if isinstance(v,dict):return {k:rebase(x) for k,x in v.items()}
        return v
    state=rebase(state)
    if state["status"]!=meta.get("status"):raise RuntimeError("MEDIA_RESULT_STATUS_MISMATCH")
    if state.get("sources")!=[{"path":x["path"],"sha256":x["sha256"]} for x in record["sources"].values()]:
        raise RuntimeError("MEDIA_RESULT_SOURCE_ORDER_MISMATCH")
    if state["status"]=="PASS":
        master=Path(state["master"])
        if not master.is_relative_to(target/"work") or sha(master)!=state["master_sha256"]:raise RuntimeError("MEDIA_MASTER_HASH_MISMATCH")
        info,errors=mechanical(master,state["analysis"]["audio_expected"])
        entry=state["attempts"][-1]
        if entry.get("status")!="PASS" or entry.get("errors")!=[] or entry.get("sha256")!=state["master_sha256"] or entry.get("candidate")!=str(master):
            raise RuntimeError("MEDIA_MASTER_EVIDENCE_MISMATCH")
        if errors or semantic_errors(entry["inspection"],state["master_sha256"],info["frames"]):
            raise RuntimeError("MEDIA_MASTER_QA_FAILED")
        for p in state["analysis"]["frame_plans"]:
            if sha(p["path"])!=p["sha256"]:raise RuntimeError("MEDIA_FRAME_PLAN_HASH_MISMATCH")
    (target/"state_local.json").write_text(json.dumps(state,ensure_ascii=False,indent=2),encoding="utf-8")
    return {"status":state["status"],"state_path":str(target/"state_local.json"),"master":state.get("master")}

def main():
    p=argparse.ArgumentParser();sub=p.add_subparsers(dest="mode",required=True)
    q=sub.add_parser("prepare");q.add_argument("session");q.add_argument("job");q.add_argument("run_id");q.add_argument("head_sha");q.add_argument("root");q.add_argument("sources",nargs="+");q.add_argument("--authorized",action="store_true")
    q=sub.add_parser("restore");q.add_argument("result");q.add_argument("root")
    a=p.parse_args()
    if a.mode=="prepare":r=prepare(a.sources,json.loads(Path(a.session).read_text()),a.job,a.run_id,a.head_sha,a.root,authorized=a.authorized)
    else:r=restore(a.result,a.root)
    print(json.dumps(r,ensure_ascii=False))
    return 0 if r.get("status")!="BLOCKED" else 2

if __name__=="__main__":raise SystemExit(main())
