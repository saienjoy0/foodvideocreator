"""Ephemeral encrypted TTS runner: no additional repository secret is required.

The client trusts the public key artifact only from the exact GitHub run and
commit it started. Private key exists only in the runner's private temp dir.
Only an authenticated encrypted request and encrypted WAV result are exchanged.
"""
from __future__ import annotations
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from .v11_voice_transport import aad,keygen,open_request,seal_result
from .v11_voice_recovery import run_recovery,validate_request

REPO="saienjoy0/foodvideocreator"
BRANCH="tic-preprocess-qa-20261130"

def init(job,root):
    aad(job,"session")
    root=Path(root);root.mkdir(parents=True,exist_ok=True,mode=0o700)
    keygen(root/"private.pem",root/"public.pem")
    p=root/"public.pem"
    info={"version":1,"job":job,"run_id":os.environ.get("GITHUB_RUN_ID"),
          "head_sha":os.environ.get("GITHUB_SHA"),"public_pem":p.read_text(),
          "public_sha256":hashlib.sha256(p.read_bytes()).hexdigest()}
    (root/"session.json").write_text(json.dumps(info),encoding="utf-8")
    return info

def wait_request(job,root,*,wait_seconds=300):
    aad(job,"session");root=Path(root)
    if not 0<wait_seconds<=900:raise ValueError("invalid wait budget")
    deadline=time.monotonic()+wait_seconds
    path=f"repos/{REPO}/contents/v11_ephemeral_requests/{job}.enc.json?ref={BRANCH}"
    while time.monotonic()<deadline:
        proc=subprocess.run(["gh","api",path],capture_output=True,text=True,timeout=20)
        if proc.returncode:
            time.sleep(5);continue
        meta=json.loads(proc.stdout)
        if meta.get("encoding")!="base64" or meta.get("size",0)>262144:
            raise RuntimeError("INVALID_ENCRYPTED_REQUEST_SIZE")
        envelope=json.loads(base64.b64decode(meta["content"]))
        if envelope.get("job")!=job:raise RuntimeError("SESSION_JOB_MISMATCH")
        return envelope
    raise RuntimeError("EPHEMERAL_REQUEST_WAIT_EXPIRED")

def synthesize(job,root,envelope,output):
    aad(job,"session");root=Path(root);output=Path(output)
    from importlib.metadata import version
    if version("google-genai")!="2.25.0":raise RuntimeError("GEMINI_SDK_VERSION_MISMATCH")
    if envelope.get("job")!=job:raise RuntimeError("SESSION_JOB_MISMATCH")
    request,key=open_request(envelope,(root/"private.pem").read_bytes())
    validate_request(request)
    provider=[sys.executable,str(Path(__file__).resolve().parents[1]/"examples"/"gemini_voice_command.py")]
    wav=root/"wav";status="BLOCKED"
    try:
        for _ in range(3):
            state=run_recovery(request,wav,provider,timeout=75,max_seconds=420)
            status=state["status"]
            if status=="COMPLETE" or "CREDENTIAL_OR_SPENDING_CAP" in state["failed"].values():break
    finally:
        if (wav/"manifest.json").is_file():
            output.parent.mkdir(parents=True,exist_ok=True)
            tmp=output.with_suffix(".tmp")
            tmp.write_text(json.dumps(seal_result(wav,job,key)),encoding="utf-8")
            tmp.replace(output)
    return status

def main():
    p=argparse.ArgumentParser();p.add_argument("mode",choices=["init","run"]);p.add_argument("job");p.add_argument("root");p.add_argument("--output");p.add_argument("--wait",type=int,default=300)
    a=p.parse_args()
    if a.mode=="init":
        init(a.job,a.root);return 0
    if not a.output:p.error("--output required")
    status=synthesize(a.job,a.root,wait_request(a.job,a.root,wait_seconds=a.wait),a.output)
    print(json.dumps({"status":status}))
    return 0 if status=="COMPLETE" else 2

if __name__=="__main__":raise SystemExit(main())
