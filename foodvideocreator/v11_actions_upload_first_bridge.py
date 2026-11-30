"""Resumable upload-first bridge for authenticated gh or equivalent host.
One commit publishes the complete verified data and triggers the runner.
Existing v1 jobs remain recoverable by the legacy bridge.
"""
from __future__ import annotations
import base64,json,os,secrets,time
from pathlib import Path
from .v11_actions_bridge import api,gh,REPO,BRANCH
from .v11_actions_ephemeral_bridge import put_exact,artifact,download
from .v11_media_upload_first import Progress,handoff,wrap_key,blob_sha,verify_local
from .v11_media_client import prepare,prepare_rpc,prepare_final,prepare_resume,restore
from .v11_gemini_resilience import atomic,canonical
from .preprocess_gate import sha

WORKFLOW="tic-v11-media-upload-first.yml"
def save(path,obj):atomic(path,canonical(obj))

def publish(root):
    root=Path(root);progress=Progress(root);job=progress.index["job"]
    prefix=f"v11_media_v3/{job}/";marker=f"v11_media_v3_ready/{job}.json"
    # If a previous commit succeeded before its receipt, recover that commit
    # from the immutable marker's history rather than triggering a second job.
    try:existing=api(f"repos/{REPO}/contents/{marker}?ref={BRANCH}")
    except RuntimeError:existing=None
    if existing:
        expected={"version":3,"job":job,"header_sha256":progress.index["header_sha256"]}
        if json.loads(base64.b64decode(existing["content"]))!=expected:raise RuntimeError("V3_READY_CONFLICT")
        for row in progress.index["files"]:
            remote=api(f"repos/{REPO}/contents/{prefix}{row['name']}?ref={BRANCH}")
            if remote["sha"]!=row["git_blob_sha"]:raise RuntimeError("V3_PUBLISHED_HASH")
            progress.record(row["name"],remote["sha"])
        history=api(f"repos/{REPO}/commits?sha={BRANCH}&path={marker}&per_page=2")
        if len(history)!=1:raise RuntimeError("V3_READY_HISTORY")
        return history[0]["sha"]
    elements=[]
    for row in progress.index["files"]:
        name=row["name"];raw=(root/name).read_bytes();expected=row["git_blob_sha"]
        if blob_sha(raw)!=expected:raise RuntimeError("V3_LOCAL_BLOB_CHANGED")
        # Check object existence even if local receipt was lost. Unreferenced
        # objects can expire, so never trust receipts alone.
        try:found=api(f"repos/{REPO}/git/blobs/{expected}")
        except RuntimeError:found=None
        if found is None:
            found=api(f"repos/{REPO}/git/blobs","POST",{"content":base64.b64encode(raw).decode(),"encoding":"base64"})
        if found["sha"]!=expected:raise RuntimeError("V3_REMOTE_BLOB_HASH")
        progress.record(name,expected)
        elements.append({"path":prefix+name,"mode":"100644","type":"blob","sha":expected})
    ready=progress.ready();raw=canonical(ready)
    b=api(f"repos/{REPO}/git/blobs","POST",{"content":base64.b64encode(raw).decode(),"encoding":"base64"})
    if b["sha"]!=blob_sha(raw):raise RuntimeError("V3_READY_BLOB_HASH")
    elements.append({"path":marker,"mode":"100644","type":"blob","sha":b["sha"]})
    for _ in range(4):
        head=api(f"repos/{REPO}/git/ref/heads/{BRANCH}")["object"]["sha"]
        parent=api(f"repos/{REPO}/git/commits/{head}")
        tree=api(f"repos/{REPO}/git/trees","POST",{"base_tree":parent["tree"]["sha"],"tree":elements})
        commit=api(f"repos/{REPO}/git/commits","POST",{"message":"Ready encrypted media "+job,"tree":tree["sha"],"parents":[head]})
        try:
            api(f"repos/{REPO}/git/refs/heads/{BRANCH}","PATCH",{"sha":commit["sha"],"force":False})
            return commit["sha"]
        except RuntimeError:
            # A lost response may mean the ref update succeeded.
            try:exists=api(f"repos/{REPO}/contents/{marker}?ref={BRANCH}")
            except RuntimeError:exists=None
            if exists:return publish(root)
            time.sleep(2)
    raise RuntimeError("V3_BRANCH_CONFLICT")

def run(root,*,sources=None,final_files=None,gemini_request=None,resume_from=None,authorized=False,max_wait=7200):
    if not authorized:raise RuntimeError("AUTHORIZED_MEDIA_REQUIRED")
    if os.getenv("FVC_PUBLIC_CIPHERTEXT_ALLOWED")!="1":raise RuntimeError("PUBLIC_CIPHERTEXT_TRANSFER_CONSENT_REQUIRED")
    if sum(bool(x) for x in (sources,final_files,gemini_request,resume_from))!=1:raise ValueError("one operation required")
    if not 0<max_wait<=10800:raise ValueError("invalid wait")
    root=Path(root).resolve();root.mkdir(parents=True,exist_ok=True,mode=0o700)
    op="stage00" if sources else "stage00_resume" if resume_from else "final_qa" if final_files else "gemini_json"
    inputs=[Path(x).resolve() for x in (sources or final_files or ([resume_from[0],Path(resume_from[1])/"client.json"] if resume_from else [gemini_request]))]
    identity={"operation":op,"inputs":[{"path":str(x),"sha256":sha(x)} for x in inputs]}
    statefile=root/"upload_first_state.json"
    state=json.loads(statefile.read_text()) if statefile.exists() else {"identity":identity,"job":secrets.token_hex(16),"commit":None,"run_id":None,"reruns":0}
    if state["identity"]!=identity:raise RuntimeError("V3_JOB_INPUT_CHANGED")
    def persist():save(statefile,state)
    persist()
    job=state["job"]
    if not (root/"header.json").exists():
        if sources:prepare(inputs,None,job,None,None,root,authorized=True)
        elif resume_from:prepare_resume(*resume_from,None,job,None,None,root,authorized=True)
        elif final_files:prepare_final(*inputs,None,job,None,None,root,authorized=True)
        else:prepare_rpc(inputs[0],None,job,None,None,root,authorized=True)
    verify_local(root);handoff(root,authorized=True)
    if not state["commit"]:state["commit"]=publish(root);persist()
    deadline=time.monotonic()+max_wait
    while time.monotonic()<deadline:
        if not state["run_id"]:
            runs=api(f"repos/{REPO}/actions/workflows/{WORKFLOW}/runs?head_sha={state['commit']}&branch={BRANCH}&per_page=10")
            hits=[x for x in runs.get("workflow_runs",[]) if x["head_sha"]==state["commit"] and x["head_branch"]==BRANCH]
            if len(hits)>1:raise RuntimeError("V3_DUPLICATE_RUN")
            if not hits:time.sleep(5);continue
            state["run_id"]=hits[0]["id"];persist()
        rid=state["run_id"];r=api(f"repos/{REPO}/actions/runs/{rid}")
        if r["head_sha"]!=state["commit"] or r["head_branch"]!=BRANCH:raise RuntimeError("V3_RUN_IDENTITY")
        attempt=r["run_attempt"]
        if attempt>3:raise RuntimeError("V3_ATTEMPT_BUDGET")
        resultname=f"tic-v3-result-{job}-{attempt}"
        if r["status"]=="completed":
            if artifact(rid,resultname):
                folder=root/f"download_result_{attempt}";folder.mkdir(exist_ok=True)
                result=folder/"result.enc"
                if not result.is_file():gh(["run","download",str(rid),"--repo",REPO,"--name",resultname,"--dir",str(folder)],timeout=240)
                # Stable compatibility location for existing spool callers.
                stable=root/"download_result/result.enc"
                if not stable.exists():atomic(stable,result.read_bytes())
                elif stable.read_bytes()!=result.read_bytes():raise RuntimeError("V3_RESULT_CHANGED")
                restored=restore(stable,root)
                if restored["status"]=="PASS" and r["conclusion"]!="success":raise RuntimeError("V3_CONCLUSION_MISMATCH")
                return {**restored,"run_id":rid,"conclusion":r["conclusion"]}
            if r["conclusion"] not in ("failure","cancelled","timed_out") or attempt>=3:raise RuntimeError("V3_NO_RESULT")
            # Reserve rerun before request to bound retries even if interrupted.
            if state.get("rerun_requested_attempt")==attempt:
                time.sleep(5);continue
            state["rerun_requested_attempt"]=attempt;state["reruns"]+=1;persist()
            api(f"repos/{REPO}/actions/runs/{rid}/rerun-failed-jobs","POST",{})
            time.sleep(5);continue
        pubname=f"tic-v3-public-{job}-{attempt}"
        if artifact(rid,pubname):
            session=download(rid,pubname,root/f"public_{attempt}","session.json")
            envelope=wrap_key(root,session,rid,state["commit"],attempt)
            path=f"v11_media_v3_keys/{job}/{rid}-{attempt}.json"
            # RSA-OAEP is randomized. Persist exact envelope before publishing,
            # so a retry of the same attempt is idempotent.
            ep=root/f"key_{attempt}.json"
            if ep.exists():
                old=json.loads(ep.read_text())
                if {k:v for k,v in old.items() if k!="key"}!={k:v for k,v in envelope.items() if k!="key"}:raise RuntimeError("V3_SESSION_KEY_CHANGED")
                envelope=old
            else:save(ep,envelope)
            if state.get("key_published_attempt")!=attempt:
                put_exact(path,envelope,"Deliver encrypted key "+job);state["key_published_attempt"]=attempt;persist()
        time.sleep(5)
    raise RuntimeError("V3_WAIT_DEFERRED")
