"""Report deployment prerequisites without reading or exposing credentials."""
from __future__ import annotations
import importlib.metadata
import os
import shutil

def check(*,require_authorization=True):
    blockers=[]
    if require_authorization and os.getenv("FVC_MEDIA_EDIT_AUTHORIZED")!="1":
        blockers.append("AUTHORIZED_MEDIA_REQUIRED")
    try: sdk=importlib.metadata.version("google-genai")
    except importlib.metadata.PackageNotFoundError: sdk=None
    if sdk!="2.25.0":blockers.append("GEMINI_SDK_2_25_0_REQUIRED")
    credential=bool(os.getenv("GEMINI_API_KEY","").strip())
    if not credential:blockers.append("GEMINI_API_KEY_REQUIRED")
    tools={name:bool(shutil.which(name)) for name in ("ffmpeg","ffprobe","tesseract")}
    blockers.extend("MISSING_COMMAND:"+name for name,available in tools.items() if not available)
    return {"status":"BLOCKED" if blockers else "PREREQUISITES_PRESENT",
            "blockers":blockers,"sdk_version":sdk,"credential_present":credential,
            "edit_authorization_present":os.getenv("FVC_MEDIA_EDIT_AUTHORIZED")=="1",
            "tools":tools,"actual_api_call_verified":False}

def require(*,require_authorization=True):
    report=check(require_authorization=require_authorization)
    if report["blockers"]:raise RuntimeError("V11_PREFLIGHT:"+",".join(report["blockers"]))
    return report

if __name__=="__main__":
    import json
    report=check()
    print(json.dumps(report,ensure_ascii=False))
    raise SystemExit(2 if report["blockers"] else 0)
