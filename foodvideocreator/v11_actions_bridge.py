"""Client-side private bridge to the encrypted GitHub Actions voice inbox."""
from __future__ import annotations
import base64
import json
import os
import subprocess
import time
from pathlib import Path
from .v11_voice_recovery import validate_request,wav_info
from .v11_voice_transport import seal_request,restore_result,write_private

REPO="saienjoy0/foodvideocreator"
BRANCH="tic-preprocess-qa-20261130"
WORKFLOW="tic-v11-encrypted-voice.yml"

def gh(args,payload=None,timeout=90):
    try:
        proc=subprocess.run(["gh",*args],input=json.dumps(payload) if payload is not None else None,
                            text=True,capture_output=True,check=True,timeout=timeout)
        return proc.stdout
    except (OSError,subprocess.SubprocessError):
        raise RuntimeError("GITHUB_PRIVATE_BRIDGE_UNAVAILABLE") from None

def api(path,method="GET",payload=None):
    args=["api",path,"--method",method]
    if payload is not None: args+=["--input","-"]
    return json.loads(gh(args,payload))

def synthesize_batch(request,output_dir,*,max_wait=3600):
    identity=validate_request(request)
    if not 0<max_wait<=7200:raise ValueError("invalid waiting budget")
    pub=Path(os.getenv("FVC_TRANSPORT_PUBLIC_KEY",""))
    if not pub.is_file():raise RuntimeError("V11_TRANSPORT_PUBLIC_KEY_REQUIRED")
    root=Path(output_dir).resolve();root.mkdir(parents=True,exist_ok=True,mode=0o700)
    state_file=root/"bridge.json";key_file=root/"request.key"
    if state_file.exists():
        state=json.loads(state_file.read_text())
        if state["identity"]!=identity: raise RuntimeError("LOCKED_VOICE_REQUEST_CHANGED")
        if not key_file.is_file():raise RuntimeError("V11_LOCAL_REQUEST_KEY_LOST")
    else:
        envelope,key=seal_request(request,pub.read_bytes())
        write_private(key_file,key)
        state={"identity":identity,"job":envelope["job"],"envelope":envelope,"commit":None,"run_id":None}
        state_file.write_text(json.dumps(state),encoding="utf-8")
    def save():
        tmp=state_file.with_suffix(".tmp");tmp.write_text(json.dumps(state));tmp.replace(state_file)
    job=state["job"]
    if not state.get("commit"):
        remote=f"repos/{REPO}/contents/v11_voice_inbox/{job}.enc.json"
        encoded=base64.b64encode(json.dumps(state["envelope"]).encode()).decode()
        try:
            result=api(remote,"PUT",{"message":"v11 encrypted voice request "+job,"branch":BRANCH,"content":encoded})
            state["commit"]=result["commit"]["sha"]
        except RuntimeError:
            # A prior upload may have succeeded before a transport interruption.
            existing=api(remote+"?ref="+BRANCH)
            if json.loads(base64.b64decode(existing["content"]))!=state["envelope"]:raise RuntimeError("VOICE_INBOX_IDENTITY_MISMATCH")
            commits=api(f"repos/{REPO}/commits?sha={BRANCH}&path=v11_voice_inbox/{job}.enc.json&per_page=1")
            state["commit"]=commits[0]["sha"]
        save()
    deadline=time.monotonic()+max_wait
    result_dir=root/"wav";result_dir.mkdir(exist_ok=True)
    key=key_file.read_bytes()
    while time.monotonic()<deadline:
        if not state.get("run_id"):
            runs=api(f"repos/{REPO}/actions/workflows/{WORKFLOW}/runs?head_sha={state['commit']}&branch={BRANCH}&per_page=10")
            matches=[r for r in runs.get("workflow_runs",[]) if r["head_sha"]==state["commit"]]
            if not matches:time.sleep(10);continue
            state["run_id"]=matches[0]["id"];save()
        run=api(f"repos/{REPO}/actions/runs/{state['run_id']}")
        if run["status"]!="completed":time.sleep(10);continue
        attempt=int(run["run_attempt"])
        download=root/f"attempt_{attempt}"
        download.mkdir(exist_ok=True)
        envelope=download/"result.enc.json"
        if not envelope.is_file():
            gh(["run","download",str(state["run_id"]),"--repo",REPO,"--name",
                f"tic-v11-{job}-attempt-{attempt}","--dir",str(download)],timeout=180)
        restore_result(json.loads(envelope.read_text()),job,key,result_dir)
        manifest=json.loads((result_dir/"manifest.json").read_text())
        if manifest.get("request_sha256")!=identity:raise RuntimeError("VOICE_RESULT_REQUEST_MISMATCH")
        if run["conclusion"]=="success" and manifest.get("status")=="COMPLETE":
            import hashlib
            for line in request["lines"]:
                entry=manifest["success"].get(line["id"])
                info=wav_info(result_dir/(line["id"]+".wav"))
                expected=hashlib.sha256(line["text"].encode()).hexdigest()
                if not entry or not info or entry.get("sha256")!=info["sha256"] or entry.get("text_sha256")!=expected:
                    raise RuntimeError("VOICE_RESULT_WAV_INTEGRITY")
            return {"status":"COMPLETE","run_id":state["run_id"],"attempt":attempt,"wav_dir":str(result_dir),"manifest":manifest}
        if "CREDENTIAL_OR_SPENDING_CAP" in manifest.get("failed",{}).values():
            raise RuntimeError("GEMINI_CREDENTIAL_OR_SPENDING_CAP")
        if attempt>=3:raise RuntimeError("VOICE_RECOVERY_BUDGET_EXHAUSTED")
        # GitHub rerun restores the previous encrypted artifact, preserving success WAVs.
        gh(["run","rerun",str(state["run_id"]),"--repo",REPO,"--failed"])
        time.sleep(15)
    raise RuntimeError("VOICE_WORKFLOW_WAIT_BUDGET_EXHAUSTED")

class ActionsVoiceProvider:
    def synthesize_batch(self,request,output_dir):
        root=Path(output_dir)
        if (root/"ephemeral_bridge.json").exists():
            from .v11_actions_ephemeral_bridge import synthesize_batch as ephemeral
            return ephemeral(request,output_dir)
        if (root/"bridge.json").exists() or os.getenv("FVC_VOICE_TRANSPORT")=="static":
            return synthesize_batch(request,output_dir)
        from .v11_actions_ephemeral_bridge import synthesize_batch as ephemeral
        return ephemeral(request,output_dir)
    def synthesize(self,text,output_path,profile):
        import shutil
        req={"profile":profile,"lines":[{"id":"a001","text":text}]}
        result=self.synthesize_batch(req,Path(output_path).parent/"voice_bridge")
        shutil.copyfile(Path(result["wav_dir"])/"a001.wav",output_path)
        return result
