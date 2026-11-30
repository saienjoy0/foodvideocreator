"""Authenticated gh client for ephemeral GitHub TTS sessions.

No additional transport secret. Immutable requests, bounded retries and
checkpointed successful WAVs. Keep the job directory private and persistent.
"""
from __future__ import annotations
import base64
import hashlib
import json
import secrets
import time
from pathlib import Path
from .v11_actions_bridge import api,gh,REPO,BRANCH
from .v11_ephemeral_client import prepare,recover,collect
from .v11_voice_recovery import validate_request

WORKFLOW="tic-v11-ephemeral-voice.yml"

def save(path,data):
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data,ensure_ascii=False),encoding="utf-8")
    tmp.replace(path)

def put_exact(path,body,message):
    remote=f"repos/{REPO}/contents/{path}"
    raw=json.dumps(body,ensure_ascii=False,separators=(",",":")).encode()
    try:
        result=api(remote,"PUT",{"message":message,"branch":BRANCH,
                   "content":base64.b64encode(raw).decode()})
        return result["commit"]["sha"]
    except RuntimeError:
        old=api(remote+"?ref="+BRANCH)
        if json.loads(base64.b64decode(old["content"]))!=body:
            raise RuntimeError("EPHEMERAL_INBOX_IDENTITY_MISMATCH")
        commits=api(f"repos/{REPO}/commits?sha={BRANCH}&path={path}&per_page=1")
        return commits[0]["sha"]

def artifact(run_id,name):
    data=api(f"repos/{REPO}/actions/runs/{run_id}/artifacts?per_page=100")
    matches=[x for x in data["artifacts"] if x["name"]==name and not x["expired"]]
    if len(matches)>1:raise RuntimeError("EPHEMERAL_ARTIFACT_AMBIGUOUS")
    return matches[0] if matches else None

def download(run_id,name,root,filename):
    # Use authenticated GitHub CLI and the exact run. The session document
    # validates run, commit, job and key hash again before encryption.
    root.mkdir(parents=True,exist_ok=True)
    out=root/filename
    if not out.is_file():
        gh(["run","download",str(run_id),"--repo",REPO,"--name",name,"--dir",str(root)],timeout=180)
    if not out.is_file():raise RuntimeError("EPHEMERAL_ARTIFACT_FILE_MISSING")
    return json.loads(out.read_text(encoding="utf-8"))

def synthesize_batch(request,output_dir,*,max_wait=3600,max_sessions=3):
    identity=validate_request(request)
    if not 0<max_wait<=7200 or not 1<=max_sessions<=5:raise ValueError("invalid recovery budget")
    root=Path(output_dir).resolve();root.mkdir(parents=True,exist_ok=True,mode=0o700)
    state_path=root/"ephemeral_bridge.json"
    state=json.loads(state_path.read_text()) if state_path.exists() else {"identity":identity,"sessions":[]}
    if state["identity"]!=identity:raise RuntimeError("LOCKED_VOICE_REQUEST_CHANGED")
    deadline=time.monotonic()+max_wait
    def checkpoint():save(state_path,state)
    def gathered():
        return collect(request,[root/s["job"] for s in state["sessions"] if s.get("recovered")],root/"combined")
    while time.monotonic()<deadline:
        combined=gathered()
        if combined["status"]=="COMPLETE":
            return {"status":"COMPLETE","run_id":state["sessions"][-1].get("run_id"),"wav_dir":combined["wav_dir"],
                    "manifest":json.loads((root/"combined/manifest.json").read_text()),"sessions":len(state["sessions"])}
        current=state["sessions"][-1] if state["sessions"] and not state["sessions"][-1].get("finished") else None
        if current is None:
            if len(state["sessions"])>=max_sessions:raise RuntimeError("VOICE_RECOVERY_BUDGET_EXHAUSTED")
            current={"job":secrets.token_hex(16),"commit":None,"run_id":None,"uploaded":False,"finished":False}
            state["sessions"].append(current);checkpoint()
        job=current["job"];folder=root/job
        folder.mkdir(exist_ok=True,mode=0o700)
        subset_file=folder/"subset.json"
        if not subset_file.exists():save(subset_file,combined["missing_request"])
        subset=json.loads(subset_file.read_text())
        if subset["profile"]!=request["profile"] or subset["lines"]!=combined["missing_request"]["lines"]:
            raise RuntimeError("EPHEMERAL_SUBSET_CHANGED")
        if not current["commit"]:
            current["commit"]=put_exact(f"v11_ephemeral_sessions/{job}.json",{"version":1,"job":job},"Start encrypted TTS session "+job);checkpoint()
        if not current["run_id"]:
            runs=api(f"repos/{REPO}/actions/workflows/{WORKFLOW}/runs?head_sha={current['commit']}&branch={BRANCH}&per_page=10")
            matches=[r for r in runs.get("workflow_runs",[]) if r["head_sha"]==current["commit"] and r["head_branch"]==BRANCH]
            if not matches:time.sleep(5);continue
            current["run_id"]=matches[0]["id"];checkpoint()
        run_id=current["run_id"]
        run=api(f"repos/{REPO}/actions/runs/{run_id}")
        if run["head_sha"]!=current["commit"] or run["head_branch"]!=BRANCH or int(run.get("run_attempt",1))!=1:
            raise RuntimeError("EPHEMERAL_RUN_IDENTITY_CHANGED")
        if run["status"]=="completed":
            result_name="tic-result-"+job
            if current["uploaded"] and artifact(run_id,result_name):
                result=download(run_id,result_name,folder/"download_result","result.enc.json")
                recover(subset,result,folder)
                current["recovered"]=True
                m=json.loads((folder/"wav/manifest.json").read_text())
                current["finished"]=True;checkpoint()
                if "CREDENTIAL_OR_SPENDING_CAP" in m.get("failed",{}).values():
                    gathered();raise RuntimeError("GEMINI_CREDENTIAL_OR_SPENDING_CAP")
            else:
                current["finished"]=True;current["reason"]="NO_RESULT";checkpoint()
            continue
        if not current["uploaded"]:
            name="tic-public-"+job
            if not artifact(run_id,name):time.sleep(5);continue
            session=download(run_id,name,folder/"download_public","session.json")
            envpath=folder/"request.enc.json"
            if not envpath.is_file():
                prepare(subset,session,job=job,run_id=run_id,head_sha=current["commit"],root=folder)
            put_exact(f"v11_ephemeral_requests/{job}.enc.json",json.loads(envpath.read_text()),"Submit encrypted voice request "+job)
            current["uploaded"]=True;checkpoint()
        time.sleep(5)
    gathered()
    raise RuntimeError("VOICE_WORKFLOW_WAIT_BUDGET_EXHAUSTED")

class EphemeralActionsVoiceProvider:
    def synthesize_batch(self,request,output_dir):return synthesize_batch(request,output_dir)
    def synthesize(self,text,output_path,profile):
        import shutil
        result=self.synthesize_batch({"profile":profile,"lines":[{"id":"a001","text":text}]},Path(output_path).parent/"voice_bridge")
        shutil.copyfile(Path(result["wav_dir"])/"a001.wav",output_path)
        return result
