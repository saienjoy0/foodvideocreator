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

def prepare_bundle(files,meta,session,job,run_id,head_sha,root):
    if meta.get("authorized") is not True:raise RuntimeError("AUTHORIZED_MEDIA_REQUIRED")
    if session is None:
        from .v11_media_upload_first import prepare as prepare_v3
        return prepare_v3(files,meta,job,root)
    root=Path(root).resolve();root.mkdir(parents=True,exist_ok=True,mode=0o700)
    if any((root/n).exists() for n in ("request.key","client.json","header.json")):raise RuntimeError("MEDIA_SESSION_ALREADY_PREPARED")
    data=pack(files,meta,INPUT_MAX)
    header,chunks,key=seal_input(data,session,job,run_id,head_sha)
    record={"job":job,"run_id":str(run_id),"head_sha":head_sha,"operation":meta["operation"],
            "sources":{n:{"path":str(p),"sha256":sha(p),"size":p.stat().st_size} for n,p in files.items()}}
    write_private(root/"request.key",key)
    write_private(root/"client.json",json.dumps(record).encode())
    for i,chunk in enumerate(chunks):write_private(root/f"part_{i:04d}.b64",base64.b64encode(chunk))
    write_private(root/"header.json",json.dumps(header).encode())
    return {"job":job,"chunks":len(chunks),"ciphertext_bytes":sum(map(len,chunks))}

def prepare(sources,session,job,run_id,head_sha,root,*,authorized=False):
    if not authorized:raise RuntimeError("AUTHORIZED_MEDIA_REQUIRED")
    files={}
    for i,p in enumerate(sources):
        p=Path(p).resolve()
        if p.suffix.lower() not in EXTENSIONS or not p.is_file():raise ValueError("MEDIA_SOURCE_REQUIRED")
        files[f"source_{i:03d}{p.suffix.lower()}"]=p
    if not files:raise ValueError("MEDIA_SOURCE_REQUIRED")
    return prepare_bundle(files,{"operation":"stage00","authorized":True,"sources":list(files)},session,job,run_id,head_sha,root)

def prepare_resume(previous_result,previous_root,session,job,run_id,head_sha,root,*,authorized=False):
    """Only resume evidence obtained from the authenticated previous artifact."""
    if not authorized:raise RuntimeError("AUTHORIZED_MEDIA_REQUIRED")
    previous_root=Path(previous_root).resolve()
    prior=json.loads((previous_root/"client.json").read_text())
    if prior.get("operation")!="stage00":raise RuntimeError("MEDIA_RESUME_OPERATION_INVALID")
    restored=restore(previous_result,previous_root)
    if restored["status"]!="BLOCKED":raise RuntimeError("MEDIA_RESUME_NOT_BLOCKED")
    files={n:Path(p["path"]) for n,p in prior["sources"].items() if n!="checkpoint.json"}
    cp=previous_root/"result/checkpoint.json"
    if not cp.is_file():raise RuntimeError("MEDIA_RESUME_CHECKPOINT_REQUIRED")
    from .v11_gemini_resilience import Checkpoint
    import tempfile
    with tempfile.TemporaryDirectory(prefix="tic-validate-checkpoint-") as tmp:
        count=Checkpoint(tmp).restore(cp,[{"name":n,"sha256":sha(p)} for n,p in files.items()])
    state=json.loads(Path(restored["state_path"]).read_text())
    if count!=state.get("checkpoint_entries"):raise RuntimeError("MEDIA_RESUME_CHECKPOINT_COUNT_MISMATCH")
    names=list(files)
    files["checkpoint.json"]=cp
    return prepare_bundle(files,{"operation":"stage00","authorized":True,"sources":names,"resume_checkpoint":True},session,job,run_id,head_sha,root)

def prepare_final(final,body,thumbnail,payload,session,job,run_id,head_sha,root,*,authorized=False):
    if not authorized:raise RuntimeError("AUTHORIZED_MEDIA_REQUIRED")
    files={n:Path(p).resolve() for n,p in (("final.mp4",final),("body.mp4",body),("thumbnail.jpg",thumbnail),("payload.json",payload))}
    return prepare_bundle(files,{"operation":"final_qa","authorized":True},session,job,run_id,head_sha,root)

def prepare_rpc(request,session,job,run_id,head_sha,root,*,authorized=False):
    if not authorized:raise RuntimeError("AUTHORIZED_MEDIA_REQUIRED")
    from .v11_remote_gemini import MODELS,MIMES,request_id
    request=Path(request).resolve()
    spec=json.loads(request.read_text())
    if spec.get("version")!=1 or spec.get("model") not in MODELS:raise RuntimeError("REMOTE_GEMINI_REQUEST_INVALID")
    files={"request.json":request}
    for p in spec["parts"]:
        if "file" not in p:continue
        from .v11_media_transport import safe_name
        name=safe_name(p["file"])
        if "/" in name or name in files:raise RuntimeError("REMOTE_GEMINI_PART_INVALID")
        path=request.parent/name
        if p["mime"] not in MIMES or not name.endswith(MIMES[p["mime"]]) or sha(path)!=p["sha256"]:raise RuntimeError("REMOTE_GEMINI_PART_HASH_MISMATCH")
        files[name]=path
    return prepare_bundle(files,{"operation":"gemini_json","authorized":True},session,job,run_id,head_sha,root)

def connector_handoff(root,*,allow_public_ciphertext=False):
    """Export ciphertext-only line-wrapped TXT files for the ChatGPT file reader.

    Never include local request.key, client.json, original media or transcripts.
    Git blob SHA-1 checks exact reconstructed bytes before publishing the tree.
    """
    if not allow_public_ciphertext:raise RuntimeError("PUBLIC_CIPHERTEXT_TRANSFER_CONSENT_REQUIRED")
    import hashlib
    root=Path(root).resolve()
    header=json.loads((root/"header.json").read_text())
    from .v11_media_transport import digest,CHUNK
    from .v11_voice_transport import aad
    job=header["job"];aad(job,"media-session")
    records=[]
    out=root/"handoff";out.mkdir(exist_ok=False,mode=0o700)
    for i,entry in enumerate(header["chunks"]):
        name=f"part_{i:04d}.b64";raw=(root/name).read_bytes()
        data=base64.b64decode(raw,validate=True)
        if not 0<len(data)<=CHUNK or len(data)!=entry["size"] or digest(data)!=entry["sha256"]:
            raise RuntimeError("MEDIA_HANDOFF_CHUNK_MISMATCH")
        txt=out/(name+".txt")
        txt.write_bytes(b"\n".join(raw[j:j+1024] for j in range(0,len(raw),1024)))
        records.append({"name":name,"path":str(txt),"bytes":len(raw),
                        "git_blob_sha":hashlib.sha1(b"blob "+str(len(raw)).encode()+b"\0"+raw).hexdigest(),
                        "format":"base64_lines"})
    raw=(root/"header.json").read_bytes()
    txt=out/"header.txt";txt.write_bytes(raw)
    records.append({"name":"header.json","path":str(txt),"bytes":len(raw),
                    "git_blob_sha":hashlib.sha1(b"blob "+str(len(raw)).encode()+b"\0"+raw).hexdigest(),"format":"exact_json"})
    manifest={"job":job,"run_id":header["run_id"],"head_sha":header["head_sha"],"files":records}
    (out/"index.json").write_text(json.dumps(manifest,indent=2))
    return manifest

def restore(result,root):
    root=Path(root).resolve();record=json.loads((root/"client.json").read_text())
    data=open_output(Path(result).read_bytes(),record["job"],(root/"request.key").read_bytes())
    target=root/"result"
    # Revalidate the authenticated archive on every resume. Never trust a
    # previously extracted state file without the encrypted original.
    import tempfile
    import shutil
    staging=Path(tempfile.mkdtemp(prefix=".restore-",dir=root))
    fresh=staging/"result"
    try:
        m=unpack(data,fresh,OUTPUT_MAX)
        if target.exists():
            for n,entry in m["files"].items():
                if sha(target/n)!=entry["sha256"]:raise RuntimeError("MEDIA_RESTORED_FILE_CHANGED")
        else:fresh.replace(target)
    finally:shutil.rmtree(staging)
    meta=m["metadata"]
    if meta.get("operation")!=record["operation"]:raise RuntimeError("MEDIA_RESULT_OPERATION_MISMATCH")
    expected={n:{k:p[k] for k in ("sha256","size")} for n,p in record["sources"].items()}
    if meta.get("input_files")!=expected:raise RuntimeError("MEDIA_RESULT_INPUT_MISMATCH")
    for p in record["sources"].values():
        if sha(p["path"])!=p["sha256"]:raise RuntimeError("MEDIA_ORIGINAL_CHANGED")
    if record["operation"]=="gemini_json":
        from .v11_remote_gemini import request_id
        report=json.loads((target/"response.json").read_text())
        spec=json.loads(Path(record["sources"]["request.json"]["path"]).read_text())
        if report.get("request_id")!=request_id(spec):raise RuntimeError("REMOTE_GEMINI_RESPONSE_IDENTITY")
        if (meta.get("status")=="PASS")!=isinstance(report.get("response"),dict):raise RuntimeError("REMOTE_GEMINI_RESPONSE_STATUS_MISMATCH")
        return {"status":meta["status"],"report_path":str(target/"response.json")}
    if record["operation"]=="final_qa":
        from .v11_admission import FINAL_CHECKS
        from .preprocess_gate import DETECTORS,probe
        report=json.loads((target/"report.json").read_text())
        payload=json.loads(Path(record["sources"]["payload.json"]["path"]).read_text())
        expected_sha={"sha256":record["sources"]["final.mp4"]["sha256"],"approved_video_sha256":record["sources"]["body.mp4"]["sha256"],"approved_thumbnail_sha256":record["sources"]["thumbnail.jpg"]["sha256"],"master_sha256":payload["master_sha256"]}
        if any(report.get(k)!=v for k,v in expected_sha.items()):raise RuntimeError("MEDIA_FINAL_RESULT_IDENTITY_MISMATCH")
        frames=probe(record["sources"]["final.mp4"]["path"])["frames"]
        ok=report.get("findings")==[] and all((report.get("checks") or {}).get(k)=="PASS" for k in FINAL_CHECKS) and all(sorted((report.get("coverage") or {}).get(k,[]))==list(range(frames)) for k in DETECTORS)
        if (meta.get("status")=="PASS")!=ok:raise RuntimeError("MEDIA_FINAL_STATUS_MISMATCH")
        return {"status":meta["status"],"report_path":str(target/"report.json")}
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
    if state.get("sources")!=[{"path":x["path"],"sha256":x["sha256"]} for n,x in record["sources"].items() if n!="checkpoint.json"]:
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
    q=sub.add_parser("prepare-resume");q.add_argument("session");q.add_argument("job");q.add_argument("run_id");q.add_argument("head_sha");q.add_argument("root");q.add_argument("previous_result");q.add_argument("previous_root");q.add_argument("--authorized",action="store_true")
    q=sub.add_parser("prepare-final");q.add_argument("session");q.add_argument("job");q.add_argument("run_id");q.add_argument("head_sha");q.add_argument("root");q.add_argument("final");q.add_argument("body");q.add_argument("thumbnail");q.add_argument("payload");q.add_argument("--authorized",action="store_true")
    q=sub.add_parser("prepare-rpc");q.add_argument("session");q.add_argument("job");q.add_argument("run_id");q.add_argument("head_sha");q.add_argument("root");q.add_argument("request");q.add_argument("--authorized",action="store_true")
    q=sub.add_parser("handoff");q.add_argument("root");q.add_argument("--allow-public-ciphertext",action="store_true")
    q=sub.add_parser("restore");q.add_argument("result");q.add_argument("root")
    a=p.parse_args()
    if a.mode=="prepare":r=prepare(a.sources,json.loads(Path(a.session).read_text()),a.job,a.run_id,a.head_sha,a.root,authorized=a.authorized)
    elif a.mode=="prepare-resume":r=prepare_resume(a.previous_result,a.previous_root,json.loads(Path(a.session).read_text()),a.job,a.run_id,a.head_sha,a.root,authorized=a.authorized)
    elif a.mode=="prepare-final":r=prepare_final(a.final,a.body,a.thumbnail,a.payload,json.loads(Path(a.session).read_text()),a.job,a.run_id,a.head_sha,a.root,authorized=a.authorized)
    elif a.mode=="prepare-rpc":r=prepare_rpc(a.request,json.loads(Path(a.session).read_text()),a.job,a.run_id,a.head_sha,a.root,authorized=a.authorized)
    elif a.mode=="handoff":r=connector_handoff(a.root,allow_public_ciphertext=a.allow_public_ciphertext)
    else:r=restore(a.result,a.root)
    print(json.dumps(r,ensure_ascii=False))
    return 0 if r.get("status")!="BLOCKED" else 2

if __name__=="__main__":raise SystemExit(main())
