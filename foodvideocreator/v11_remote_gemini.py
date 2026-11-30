"""Private request spool for the existing GeminiJSON API without local SDK.

A chat controller resolves a pending request using the encrypted media worker.
Only the exact authenticated response may be reused; no mock or guessed result.
"""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
from .v11_voice_transport import write_private

MODELS={"gemini-2.5-flash","gemini-3-flash-preview"}
MIMES={"image/jpeg":".jpg","image/png":".png","audio/wav":".wav","video/mp4":".mp4"}

def canonical(value):return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()

def request_id(spec):return hashlib.sha256(canonical(spec)).hexdigest()

def make_request(model,prompt,parts,search,root):
    if model not in MODELS or not isinstance(prompt,str) or type(search) is not bool:raise ValueError("REMOTE_GEMINI_REQUEST_INVALID")
    if len(prompt.encode())>1024*1024 or len(parts)>80:raise ValueError("REMOTE_GEMINI_REQUEST_LIMIT")
    files={};items=[]
    for i,p in enumerate(parts):
        if isinstance(p,str):items.append({"text":p});continue
        data,mime=p
        if mime not in MIMES or not isinstance(data,bytes):raise ValueError("REMOTE_GEMINI_MEDIA_INVALID")
        name=f"part_{i:03d}"+MIMES[mime]
        files[name]=data
        items.append({"file":name,"mime":mime,"sha256":hashlib.sha256(data).hexdigest()})
    spec={"version":1,"model":model,"prompt":prompt,"search":search,"parts":items}
    identity=request_id(spec)
    root=Path(root).expanduser().resolve()/identity
    root.mkdir(parents=True,exist_ok=True,mode=0o700)
    request=root/"request.json"
    data=canonical(spec)
    if request.exists():
        if request.read_bytes()!=data:raise RuntimeError("REMOTE_GEMINI_REQUEST_CHANGED")
    else:write_private(request,data)
    for name,b in files.items():
        p=root/name
        if p.exists():
            if p.read_bytes()!=b:raise RuntimeError("REMOTE_GEMINI_MEDIA_CHANGED")
        else:write_private(p,b)
    return root,identity

def ask(model,prompt,parts,search,root):
    folder,identity=make_request(model,prompt,parts,search,root)
    session=folder/"session"
    response=session/"download_result/result.enc"
    if response.is_file():
        from .v11_media_client import restore
        restored=restore(response,session)
        if restored["status"]!="PASS":raise RuntimeError("REMOTE_GEMINI_CALL_BLOCKED")
        result=json.loads(Path(restored["report_path"]).read_text())
        if result.get("request_id")!=identity or not isinstance(result.get("response"),dict):raise RuntimeError("REMOTE_GEMINI_RESPONSE_IDENTITY")
        return result["response"]
    # Optional authenticated local gh path. ChatGPT uses its connector and
    # receives a clear pending ID instead of needing a local SDK or credential.
    if os.getenv("FVC_GEMINI_REMOTE_GH")=="1":
        from .v11_actions_media_bridge import run
        restored=run(session,gemini_request=folder/"request.json",authorized=True)
        if restored["status"]!="PASS":raise RuntimeError("REMOTE_GEMINI_CALL_BLOCKED")
        result=json.loads(Path(restored["report_path"]).read_text())
        if result.get("request_id")!=identity:raise RuntimeError("REMOTE_GEMINI_RESPONSE_IDENTITY")
        return result["response"]
    raise RuntimeError("V11_REMOTE_GEMINI_PENDING:"+identity)
