"""Private runtime entry point for upload bridges and manual file submission.

No source videos, secrets, reference assets or generated artifacts are committed.
The caller must provide an authorized private runtime and attachment handoff.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from .v11_actions_bridge import REPO
from .v11_voice_transport import keygen

def private_root(path):
    root=Path(path).expanduser().resolve()
    root.mkdir(parents=True,exist_ok=True,mode=0o700)
    root.chmod(0o700)
    if any((p/".git").exists() for p in (root,*root.parents)):
        raise RuntimeError("PRIVATE_RUNTIME_MUST_BE_OUTSIDE_GIT")
    return root

def digest(path):
    with open(path,"rb") as f:return hashlib.file_digest(f,"sha256").hexdigest()

def setup(root):
    """One-time on the user's authenticated runtime; do not rotate keys silently."""
    root=private_root(root)
    for cmd in ("ffmpeg","ffprobe","tesseract","gh"):
        if not shutil.which(cmd):raise RuntimeError("MISSING_RUNTIME_COMMAND:"+cmd)
    subprocess.run(["gh","auth","status"],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    langs=subprocess.run(["tesseract","--list-langs"],check=True,capture_output=True,text=True).stdout.splitlines()
    if not {"eng","jpn","chi_sim","chi_tra"}.issubset(set(langs)):raise RuntimeError("TESSERACT_LANGUAGE_PACKS_REQUIRED")
    from .fonts import find_font_face
    find_font_face()
    mode=os.getenv("FVC_VOICE_TRANSPORT","ephemeral")
    if mode not in {"ephemeral","static"}:raise RuntimeError("V11_UNKNOWN_VOICE_TRANSPORT")
    # Default uses per-run keys; never rotate a repository secret automatically.
    public=root/"runner-public.pem"
    if mode=="static":
        private=root/"runner-private.pem"
        if private.exists()!=public.exists():raise RuntimeError("PARTIAL_KEYPAIR_REQUIRES_RECOVERY")
        if not private.exists():keygen(private,public)
        with private.open("rb") as f:
            subprocess.run(["gh","secret","set","TIC_V11_TRANSPORT_PRIVATE_KEY","--repo",REPO],stdin=f,
                           stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True)
    return {"status":"SETUP_COMPLETE","root":str(root),"voice_transport":mode,
            "public_key":str(public) if public.is_file() else None,
            "local_gemini_key_present":bool(os.getenv("GEMINI_API_KEY","").strip())}

def job_paths(root,job):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}",job):raise ValueError("invalid job ID")
    path=private_root(root)/"jobs"/job
    path.mkdir(parents=True,exist_ok=True,mode=0o700)
    if path.is_symlink():raise RuntimeError("JOB_PATH_SYMLINK")
    return path

def job_args(root,job,assets,checkout):
    path=job_paths(root,job)
    checkout=Path(checkout).resolve();assets=Path(assets).resolve()
    if not assets.is_dir():raise RuntimeError("V11_RESOURCES_REQUIRED")
    for name in ("workflow/workflow_contract.yaml","rules/v4"):
        if not (checkout/name).exists():raise RuntimeError("V11_CHECKOUT_REQUIRED:"+name)
    return path,[sys.executable,"-m","foodvideocreator.cli","--db",str(path/"job.db"),"--project",job,
                 "--artifacts",str(path/"artifacts"),"--contract",str(checkout/"workflow/workflow_contract.yaml"),
                 "--rules",str(checkout/"rules/v4"),"--assets-dir",str(assets)]

def runtime_env(root):
    root=private_root(root)
    if not os.getenv("GEMINI_API_KEY","").strip():raise RuntimeError("GEMINI_API_KEY_REQUIRED_IN_PRIVATE_RUNTIME")
    pub=root/"runner-public.pem"
    mode=os.getenv("FVC_VOICE_TRANSPORT","ephemeral")
    if mode not in {"ephemeral","static"}:raise RuntimeError("V11_UNKNOWN_VOICE_TRANSPORT")
    if mode=="static" and not pub.is_file():raise RuntimeError("RUN_PRIVATE_RUNTIME_SETUP_FIRST")
    env=dict(os.environ,FVC_REQUIRE_PREPROCESS="1",FVC_VOICE_TRANSPORT=mode)
    if pub.is_file():env["FVC_TRANSPORT_PUBLIC_KEY"]=str(pub)
    return env

def run_cli(args,checkout,env):
    # CLI stdout can contain private script/evidence; keep it in the private caller.
    result=subprocess.run(args,cwd=str(Path(checkout).resolve()),env=env,check=False,text=True,capture_output=True)
    if result.returncode:
        raise RuntimeError("V11_CLI_BLOCKED:"+str(result.returncode)+"\n"+result.stdout[-6000:])
    return json.loads(result.stdout)

def submit(root,job,assets,checkout,sources,*,authorized=False):
    if not authorized:raise RuntimeError("AUTHORIZED_MEDIA_REQUIRED")
    env=runtime_env(root);env["FVC_MEDIA_EDIT_AUTHORIZED"]="1"
    path,args=job_args(root,job,assets,checkout)
    inputs=path/"inputs";inputs.mkdir(exist_ok=True)
    source_paths=[Path(s).resolve() for s in sources]
    if not source_paths or any(not p.is_file() for p in source_paths):raise ValueError("source files required")
    if any(p.suffix.lower() not in {".mp4",".mov",".mkv",".webm",".avi",".m4v"} for p in source_paths):raise ValueError("unsupported source extension")
    manifest=[{"name":f"{i:03d}{p.suffix.lower()}","sha256":digest(p)} for i,p in enumerate(source_paths)]
    state=path/"submission.json"
    if state.exists():
        if json.loads(state.read_text())!=manifest:raise RuntimeError("JOB_SOURCE_CHANGED_USE_NEW_ID")
    else:
        for p,row in zip(source_paths,manifest):
            dest=inputs/row["name"];tmp=dest.with_suffix(".partial")
            shutil.copyfile(p,tmp)
            if digest(tmp)!=row["sha256"]:raise RuntimeError("SOURCE_COPY_HASH_MISMATCH")
            tmp.replace(dest)
        state.write_text(json.dumps(manifest,indent=2),encoding="utf-8")
    stored=[inputs/x["name"] for x in manifest]
    if any(not p.is_file() or digest(p)!=x["sha256"] for p,x in zip(stored,manifest)):
        raise RuntimeError("STORED_SOURCE_CHANGED")
    if not (path/"job.db").exists():run_cli(args+["init"],checkout,env)
    return run_cli(args+["preprocess-import","--job-dir",str(path/"preprocess"),"--timeout","7200",*map(str,stored)],checkout,env)

def command(root,job,assets,checkout,text,**kwargs):
    env=runtime_env(root);env["FVC_MEDIA_EDIT_AUTHORIZED"]="1"
    path,args=job_args(root,job,assets,checkout)
    if not (path/"submission.json").is_file():raise RuntimeError("SUBMISSION_REQUIRED")
    return run_cli(args+["user",text,"--json",json.dumps(kwargs)],checkout,env)

def resume_job(root,job,assets,checkout):
    import sqlite3
    path=job_paths(root,job)
    state=path/"submission.json"
    if not state.is_file():raise RuntimeError("SUBMISSION_REQUIRED")
    if (path/"job.db").is_file():
        with sqlite3.connect(path/"job.db") as con:
            exists=con.execute("SELECT 1 FROM assets WHERE project_id=? AND role='MAIN_SOURCE'",(job,)).fetchone()
        if exists:return command(root,job,assets,checkout,"開始")
    inputs=[path/"inputs"/x["name"] for x in json.loads(state.read_text())]
    return submit(root,job,assets,checkout,inputs,authorized=True)

def main(argv=None):
    p=argparse.ArgumentParser()
    p.add_argument("--root",default="~/.tic-v11")
    p.add_argument("--checkout",default=str(Path(__file__).resolve().parents[1]))
    p.add_argument("--assets")
    s=p.add_subparsers(dest="op",required=True)
    s.add_parser("setup")
    q=s.add_parser("submit");q.add_argument("job");q.add_argument("sources",nargs="+");q.add_argument("--authorized",action="store_true")
    q=s.add_parser("user");q.add_argument("job");q.add_argument("text")
    q=s.add_parser("background");q.add_argument("job");q.add_argument("path")
    q=s.add_parser("status");q.add_argument("job")
    q=s.add_parser("resume");q.add_argument("job")
    a=p.parse_args(argv)
    if a.op=="setup":result=setup(a.root)
    elif not a.assets:p.error("--assets is required for jobs")
    elif a.op=="submit":result=submit(a.root,a.job,a.assets,a.checkout,a.sources,authorized=a.authorized)
    elif a.op=="user":result=command(a.root,a.job,a.assets,a.checkout,a.text)
    elif a.op=="resume":result=resume_job(a.root,a.job,a.assets,a.checkout)
    else:
        path,args=job_args(a.root,a.job,a.assets,a.checkout)
        if not (path/"submission.json").is_file():raise RuntimeError("SUBMISSION_REQUIRED")
        env=runtime_env(a.root);env["FVC_MEDIA_EDIT_AUTHORIZED"]="1"
        result=run_cli(args+(["background-handoff",str(Path(a.path).resolve())] if a.op=="background" else ["status"]),a.checkout,env)
    print(json.dumps(result,ensure_ascii=False,indent=2,default=str))
    return 0

if __name__=="__main__":raise SystemExit(main())
