"""GitHub worker for authorized stage00 and independent final QA.

No plaintext media or credentials in output logs. The worker receives only a
fixed operation, verified archive and explicit authorization. No user command
or executable path is accepted.
"""
from __future__ import annotations
import argparse
import base64
import json
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path
from .v11_ephemeral_voice import init,REPO,BRANCH
from .v11_media_transport import INPUT_MAX,OUTPUT_MAX,CHUNK,open_input,unpack,pack,seal_output
from .preprocess_gate import run_job,sha,semantic_errors,probe
from .v11_voice_transport import aad

def read_remote(path):
    p=subprocess.run(["gh","api",f"repos/{REPO}/contents/{path}?ref={BRANCH}"],capture_output=True,text=True,timeout=45)
    if p.returncode:return None
    x=json.loads(p.stdout)
    if x.get("encoding")!="base64" or x.get("size",0)>800000:raise RuntimeError("MEDIA_REMOTE_FILE_LIMIT")
    return base64.b64decode(x["content"],validate=False)

def receive(job,root,wait=900):
    aad(job,"media-session");deadline=time.monotonic()+wait
    prefix=f"v11_media_requests/{job}"
    while time.monotonic()<deadline:
        data=read_remote(prefix+"/header.json")
        if data is None:time.sleep(5);continue
        header=json.loads(data)
        count=len(header["chunks"])
        if not 1<=count<=(INPUT_MAX+16+CHUNK-1)//CHUNK:raise RuntimeError("MEDIA_CHUNK_COUNT")
        chunks=[]
        for i in range(count):
            s=read_remote(prefix+f"/part_{i:04d}.b64")
            if s is None:break
            chunks.append(base64.b64decode(s,validate=True))
        if len(chunks)==count:
            return open_input(header,chunks,(root/"private.pem").read_bytes(),job,os.environ["GITHUB_RUN_ID"],os.environ["GITHUB_SHA"])
        time.sleep(5)
    raise RuntimeError("MEDIA_REQUEST_WAIT_EXPIRED")

def execute(root,raw):
    root=Path(root)
    incoming=root/"input"
    m=unpack(raw,incoming,INPUT_MAX)
    meta=m["metadata"]
    if meta.get("authorized") is not True:raise RuntimeError("AUTHORIZED_MEDIA_REQUIRED")
    os.environ["FVC_MEDIA_EDIT_AUTHORIZED"]="1"
    from .v11_preflight import require
    require()
    work=root/"work";work.mkdir()
    operation=meta.get("operation")
    files={}
    if operation=="stage00":
        names=meta.get("sources")
        resume=meta.get("resume_checkpoint",False)
        if type(resume) is not bool:raise RuntimeError("MEDIA_CHECKPOINT_INVALID")
        extras={"checkpoint.json"} if resume else set()
        if not isinstance(names,list) or not names or len(set(names))!=len(names) or set(names)|extras!=set(m["files"]) or any(not re.fullmatch(r"source_[0-9]{3}\.(mp4|mov|mkv|webm|avi|m4v)",n) for n in names):
            raise RuntimeError("MEDIA_SOURCE_MANIFEST_INVALID")
        from .v11_gemini_resilience import Checkpoint
        cache=Checkpoint(root/"api_cache")
        source_identity=[{"name":n,"sha256":m["files"][n]["sha256"]} for n in names]
        restored_entries=cache.restore(incoming/"checkpoint.json",source_identity) if resume else 0
        os.environ["FVC_GEMINI_CHECKPOINT"]=str(cache.root)
        # Long-running media differs from interactive RPC: allow a full provider
        # cooldown while retaining exact validated cache entries and finite retries.
        os.environ.setdefault("FVC_GEMINI_MIN_INTERVAL","30")
        os.environ.setdefault("FVC_GEMINI_RETRY_WAIT","600")
        os.environ.setdefault("FVC_GEMINI_RATE_FLOOR","60")
        base=shlex.quote(sys.executable)+" -m foodvideocreator.v11_preprocess_adapters "
        os.environ["FVC_PREPROCESS_CLEAN"]=base+"clean"
        state=run_job([incoming/n for n in names],work,base+"analyze",shlex.quote(sys.executable)+" -m foodvideocreator.preprocess_render",base+"inspect",attempts=3,timeout=3600)
        # Include original source identities, not a second copy of source bytes.
        # Rebase every local path in the state to an explicit archive path token.
        def rebase(v):
            if isinstance(v,str):
                for prefix,alias in ((str(incoming)+os.sep,"input/"),(str(work)+os.sep,"work/")):
                    if v.startswith(prefix):return alias+v[len(prefix):]
                return v
            if isinstance(v,list):return [rebase(x) for x in v]
            if isinstance(v,dict):return {k:rebase(x) for k,x in v.items()}
            return v
        if state["status"]=="PASS":
            master=Path(state["master"]);digest=sha(master)
            if digest!=state["master_sha256"] or semantic_errors(state["attempts"][-1]["inspection"],digest,probe(master)["frames"]):
                raise RuntimeError("MEDIA_MASTER_EVIDENCE_INVALID")
            files["work/"+master.name]=master
        for plan in state.get("analysis",{}).get("frame_plans",[]):
            p=Path(plan["path"])
            if p.is_file() and sha(p)==plan["sha256"]:files["work/"+p.name]=p
        checkpoint=root/"checkpoint.json"
        state["checkpoint_entries"]=cache.export(checkpoint,source_identity)
        state["checkpoint_restored_entries"]=restored_entries
        events=cache.root/"rate_events.jsonl"
        if events.is_file():
            state["rate_events"]=[json.loads(line) for line in events.read_text().splitlines()]
        if state["status"]!="PASS":files["checkpoint.json"]=checkpoint
        report=root/"state.json";report.write_text(json.dumps(rebase(state),ensure_ascii=False),encoding="utf-8")
        files["state.json"]=report
        status=state["status"]
    elif operation=="final_qa":
        if set(m["files"])!={"final.mp4","body.mp4","thumbnail.jpg","payload.json"}:raise RuntimeError("MEDIA_FINAL_MANIFEST_INVALID")
        payload=json.loads((incoming/"payload.json").read_text())
        from .v11_preprocess_adapters import final
        payload.update(video=str(incoming/"final.mp4"),approved_video_path=str(incoming/"body.mp4"),approved_thumbnail_path=str(incoming/"thumbnail.jpg"))
        result=final(payload)
        report=root/"report.json";report.write_text(json.dumps(result,ensure_ascii=False),encoding="utf-8");files["report.json"]=report
        from .v11_admission import FINAL_CHECKS
        from .preprocess_gate import DETECTORS
        n=probe(incoming/"final.mp4")["frames"]
        status="PASS" if result["findings"]==[] and all(result["checks"].get(k)=="PASS" for k in FINAL_CHECKS) and all(sorted(result["coverage"].get(k,[]))==list(range(n)) for k in DETECTORS) else "BLOCKED"
    elif operation=="gemini_json":
        from .v11_remote_gemini import MODELS,MIMES,request_id
        spec=json.loads((incoming/"request.json").read_text())
        if spec.get("version")!=1 or spec.get("model") not in MODELS or type(spec.get("search")) is not bool or not isinstance(spec.get("prompt"),str) or not isinstance(spec.get("parts"),list) or len(spec["parts"])>80 or len(spec["prompt"].encode())>1024*1024:
            raise RuntimeError("REMOTE_GEMINI_REQUEST_INVALID")
        # The runner always calls the real pinned SDK, never a local spool.
        os.environ.pop("FVC_GEMINI_REMOTE_SPOOL",None)
        from .v11_gemini import GeminiJSON
        client=GeminiJSON(spec["model"],max_calls=3);parts=[];names={"request.json"}
        for part in spec["parts"]:
            if set(part)=={"text"} and isinstance(part["text"],str):
                parts.append(part["text"]);continue
            if set(part)!={"file","mime","sha256"} or part["mime"] not in MIMES or not re.fullmatch(r"part_[0-9]{3}\.(jpg|png|wav|mp4)",part["file"]) or part["file"] in names:
                raise RuntimeError("REMOTE_GEMINI_PART_INVALID")
            n=part["file"];names.add(n)
            if not n.endswith(MIMES[part["mime"]]) or sha(incoming/n)!=part["sha256"]:raise RuntimeError("REMOTE_GEMINI_PART_HASH_MISMATCH")
            parts.append(client.part((incoming/n).read_bytes(),part["mime"]))
        if names!=set(m["files"]):raise RuntimeError("REMOTE_GEMINI_FILE_MANIFEST_MISMATCH")
        rid=request_id(spec)
        try:
            response=client.ask(spec["prompt"],parts,search=spec["search"])
            result={"request_id":rid,"response":response};status="PASS"
        except RuntimeError as exc:
            code=str(exc)
            result={"request_id":rid,"error":code if re.fullmatch(r"[A-Z][A-Z0-9_]*(?::[A-Za-z0-9_]+)*",code) else "GEMINI_REQUEST_BLOCKED"};status="BLOCKED"
        report=root/"response.json";report.write_text(json.dumps(result,ensure_ascii=False),encoding="utf-8");files["response.json"]=report
    else:raise RuntimeError("MEDIA_OPERATION_NOT_ALLOWED")
    result=pack(files,{"operation":operation,"status":status,"input_files":m["files"]},OUTPUT_MAX)
    return status,result

def main():
    p=argparse.ArgumentParser();p.add_argument("mode",choices=["init","run"]);p.add_argument("job");p.add_argument("root");p.add_argument("--output")
    a=p.parse_args();root=Path(a.root)
    if a.mode=="init":init(a.job,root);return 0
    if not a.output:p.error("--output required")
    try:
        raw,key=receive(a.job,root)
        status,data=execute(root,raw)
        output=Path(a.output);output.parent.mkdir(parents=True,exist_ok=True)
        output.write_bytes(seal_output(data,a.job,key))
        print(json.dumps({"status":status}))
        return 0 if status=="PASS" else 2
    except Exception as exc:
        # Do not print exception contents, which can contain source text.
        print("MEDIA_WORKER_BLOCKED:"+type(exc).__name__,file=sys.stderr)
        return 2
if __name__=="__main__":raise SystemExit(main())
