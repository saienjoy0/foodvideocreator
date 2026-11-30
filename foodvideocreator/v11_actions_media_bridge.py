"""Authenticated private gh orchestrator for remote media jobs.

This implementation uses one Git commit for all ciphertext chunks (Git blobs
are uploaded first), avoiding a CI run per chunk. An interrupted local job can
resume from the recorded run and request files. No plaintext is uploaded.
"""
from __future__ import annotations
import base64
import json
import os
import secrets
import time
from pathlib import Path
from .v11_actions_bridge import api,gh,REPO,BRANCH
from .v11_actions_ephemeral_bridge import put_exact,artifact,download,save
from .v11_media_client import prepare,prepare_final,prepare_rpc,prepare_resume,restore
from .preprocess_gate import sha

WORKFLOW="tic-v11-encrypted-media.yml"

def publish_ciphertext(root,job):
    if os.getenv("FVC_PUBLIC_CIPHERTEXT_ALLOWED")!="1":raise RuntimeError("PUBLIC_CIPHERTEXT_TRANSFER_CONSENT_REQUIRED")
    prefix=f"v11_media_requests/{job}/"
    header=json.loads((root/"header.json").read_text())
    names=[f"part_{i:04d}.b64" for i in range(len(header["chunks"]))]+["header.json"]
    # A previous successful publication is immutable, even if the local state
    # was not written before a process interruption.
    try:
        found=api(f"repos/{REPO}/contents/{prefix}header.json?ref={BRANCH}")
    except RuntimeError:found=None
    if found is not None:
        if base64.b64decode(found["content"])!=(root/"header.json").read_bytes():
            raise RuntimeError("MEDIA_INBOX_IDENTITY_MISMATCH")
        for n in names[:-1]:
            f=api(f"repos/{REPO}/contents/{prefix}{n}?ref={BRANCH}")
            if base64.b64decode(f["content"])!=(root/n).read_bytes():
                raise RuntimeError("MEDIA_INBOX_CHUNK_MISMATCH")
        return
    blobs=[]
    for n in names:
        data=(root/n).read_bytes()
        b=api(f"repos/{REPO}/git/blobs","POST",{"content":base64.b64encode(data).decode(),"encoding":"base64"})
        blobs.append({"path":prefix+n,"mode":"100644","type":"blob","sha":b["sha"]})
    for _ in range(4):
        ref=api(f"repos/{REPO}/git/ref/heads/{BRANCH}")["object"]["sha"]
        parent=api(f"repos/{REPO}/git/commits/{ref}")
        tree=api(f"repos/{REPO}/git/trees","POST",{"base_tree":parent["tree"]["sha"],"tree":blobs})
        commit=api(f"repos/{REPO}/git/commits","POST",{"message":"Submit encrypted media session "+job,"tree":tree["sha"],"parents":[ref]})
        try:
            api(f"repos/{REPO}/git/refs/heads/{BRANCH}","PATCH",{"sha":commit["sha"],"force":False})
            return
        except RuntimeError:
            time.sleep(2)
    raise RuntimeError("MEDIA_BRANCH_UPDATE_CONFLICT")

def run(root,*,sources=None,final_files=None,gemini_request=None,resume_from=None,authorized=False,max_wait=7200):
    # New jobs use upload-first; existing legacy state remains readable.
    if not (Path(root)/"bridge_state.json").exists():
        from .v11_actions_upload_first_bridge import run as run_v3
        return run_v3(root,sources=sources,final_files=final_files,gemini_request=gemini_request,resume_from=resume_from,authorized=authorized,max_wait=max_wait)
    if not authorized:raise RuntimeError("AUTHORIZED_MEDIA_REQUIRED")
    if os.getenv("FVC_PUBLIC_CIPHERTEXT_ALLOWED")!="1":raise RuntimeError("PUBLIC_CIPHERTEXT_TRANSFER_CONSENT_REQUIRED")
    if sum(bool(x) for x in (sources,final_files,gemini_request,resume_from))!=1:raise ValueError("exactly one media operation required")
    if not 0<max_wait<=10800:raise ValueError("invalid wait budget")
    root=Path(root).resolve();root.mkdir(parents=True,exist_ok=True,mode=0o700)
    operation="stage00" if sources else "stage00_resume" if resume_from else "final_qa" if final_files else "gemini_json"
    inputs=[Path(x).resolve() for x in (sources or final_files or ([resume_from[0],Path(resume_from[1])/"client.json"] if resume_from else [gemini_request]))]
    identity={"operation":operation,"inputs":[{"path":str(x),"sha256":sha(x)} for x in inputs]}
    state_file=root/"bridge_state.json"
    state=json.loads(state_file.read_text()) if state_file.is_file() else {"identity":identity,"job":secrets.token_hex(16),"commit":None,"run_id":None,"published":False}
    if state["identity"]!=identity:raise RuntimeError("MEDIA_JOB_INPUT_CHANGED")
    def checkpoint():save(state_file,state)
    checkpoint()
    job=state["job"];deadline=time.monotonic()+max_wait
    if not state["commit"]:
        state["commit"]=put_exact(f"v11_media_sessions/{job}.json",{"version":1,"job":job},"Start encrypted media session "+job);checkpoint()
    while time.monotonic()<deadline:
        if not state["run_id"]:
            runs=api(f"repos/{REPO}/actions/workflows/{WORKFLOW}/runs?head_sha={state['commit']}&branch={BRANCH}&per_page=10")
            hits=[r for r in runs.get("workflow_runs",[]) if r["head_sha"]==state["commit"] and r["head_branch"]==BRANCH]
            if not hits:time.sleep(5);continue
            state["run_id"]=hits[0]["id"];checkpoint()
        rid=state["run_id"];r=api(f"repos/{REPO}/actions/runs/{rid}")
        if r["head_sha"]!=state["commit"] or r["head_branch"]!=BRANCH or r.get("run_attempt",1)!=1:
            raise RuntimeError("MEDIA_RUN_IDENTITY_CHANGED")
        if r["status"]=="completed":
            name="tic-media-result-"+job
            if not artifact(rid,name):raise RuntimeError("MEDIA_RUN_NO_ENCRYPTED_RESULT")
            p=root/"download_result";p.mkdir(exist_ok=True)
            result=p/"result.enc"
            if not result.is_file():gh(["run","download",str(rid),"--repo",REPO,"--name",name,"--dir",str(p)],timeout=240)
            restored=restore(result,root)
            if restored["status"]=="PASS" and r["conclusion"]!="success":raise RuntimeError("MEDIA_WORKFLOW_CONCLUSION_MISMATCH")
            return {**restored,"run_id":rid,"conclusion":r["conclusion"]}
        if not state["published"]:
            name="tic-media-public-"+job
            if not artifact(rid,name):time.sleep(5);continue
            session=download(rid,name,root/"public","session.json")
            if not (root/"header.json").is_file():
                if sources:prepare(inputs,session,job,rid,state["commit"],root,authorized=True)
                elif resume_from:prepare_resume(*resume_from,session,job,rid,state["commit"],root,authorized=True)
                elif final_files:prepare_final(*inputs,session,job,rid,state["commit"],root,authorized=True)
                else:prepare_rpc(inputs[0],session,job,rid,state["commit"],root,authorized=True)
            publish_ciphertext(root,job)
            state["published"]=True;checkpoint()
        time.sleep(5)
    raise RuntimeError("MEDIA_WORKFLOW_WAIT_EXPIRED")
