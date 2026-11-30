"""Chat-local execution routing. The host supplies actual native tool results.

No network calls, secrets, mock results or approval bypass. Native requests
are private handoffs, not a claim that ChatGPT has been invoked by Python.
Independent media QA still uses the existing independent Gemini adapter.
"""
from __future__ import annotations
import hashlib
import json
import os
import re
import shutil
from pathlib import Path
from .v11_voice_transport import write_private

def canonical(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()

def digest(data):
    return hashlib.sha256(data).hexdigest()

def configure(root):
    root=Path(root).resolve()
    if any((p/".git").exists() for p in (root,*root.parents)):
        raise RuntimeError("CHAT_PRIVATE_ROOT_REQUIRED")
    root.mkdir(parents=True,exist_ok=True,mode=0o700)
    root.chmod(0o700)
    for name in ("ffmpeg","ffprobe","tesseract"):
        if not shutil.which(name):raise RuntimeError("CHAT_LOCAL_TOOL_MISSING:"+name)
    os.environ["FVC_REQUIRE_PREPROCESS"]="1"
    os.environ["FVC_CHAT_LOCAL_FIRST"]="1"
    os.environ["FVC_CHAT_NATIVE_SPOOL"]=str(root/"native")
    os.environ["FVC_GEMINI_REMOTE_SPOOL"]=str(root/"gemini")
    os.environ["FVC_GEMINI_CHECKPOINT"]=str(root/"api_cache")
    # Explicit connector path; do not assume an authenticated gh executable.
    os.environ.pop("FVC_GEMINI_REMOTE_GH",None)
    return root

def native_enabled():
    return bool(os.getenv("FVC_CHAT_NATIVE_SPOOL","").strip()) and os.getenv("FVC_CHAT_LOCAL_FIRST")=="1"

def native_ask(prompt,parts=(),*,research=False):
    if not native_enabled():raise RuntimeError("CHAT_NATIVE_ROUTE_DISABLED")
    if not isinstance(prompt,str) or any(not isinstance(p,str) for p in parts):
        raise ValueError("CHAT_NATIVE_TEXT_ONLY")
    spec={"version":1,"operation":"web_research" if research else "editorial_text",
          "prompt":prompt,"parts":list(parts)}
    raw=canonical(spec);identity=digest(raw)
    root=Path(os.environ["FVC_CHAT_NATIVE_SPOOL"]).resolve()/identity
    root.mkdir(parents=True,exist_ok=True,mode=0o700)
    request=root/"request.json"
    if request.exists() and request.read_bytes()!=raw:raise RuntimeError("CHAT_NATIVE_REQUEST_CHANGED")
    if not request.exists():write_private(request,raw)
    response=root/"response.json"
    if not response.is_file():raise RuntimeError("V11_CHAT_NATIVE_PENDING:"+identity)
    envelope=json.loads(response.read_text())
    if (envelope.get("version")!=1 or envelope.get("request_sha256")!=identity
        or envelope.get("operation")!=spec["operation"] or not isinstance(envelope.get("response"),dict)
        or envelope.get("provider")!=("chatgpt_web" if research else "chatgpt")):
        raise RuntimeError("CHAT_NATIVE_RESPONSE_IDENTITY")
    result=envelope["response"]
    if research:
        from .checks import claim_evidence_result
        claims=result.get("claims");ranking=result.get("ranking")
        if not isinstance(claims,list) or not isinstance(ranking,list) or claim_evidence_result(claims)!="PASS":
            raise RuntimeError("CHAT_NATIVE_RESEARCH_EVIDENCE_MISSING")
        ids={c["claim_id"] for c in claims}
        if not ranking or any(r.get("claim_id") not in ids for r in ranking):raise RuntimeError("CHAT_NATIVE_RANKING_INVALID")
        for c in claims:
            if c.get("classification")=="unverified":continue
            if not any(s.get("position")=="supports" and str(s.get("url","")).startswith(("https://","http://")) and
                       s.get("evidence_summary") and s.get("source_title") for s in c.get("sources",[])):
                raise RuntimeError("CHAT_NATIVE_RESEARCH_EVIDENCE_MISSING")
        # No fabricated Google grounding metadata; factual verification must be
        # performed by the actual host web tool and subsequent editorial QA.
        result={**result,"research_provider":"chatgpt_web"}
    return result

def pending_code(code):
    return bool(re.fullmatch(r"V11_(?:REMOTE_GEMINI|CHAT_NATIVE)_PENDING:[a-f0-9]{64}",str(code)))

class ConnectorVoiceProvider:
    """Use existing authenticated ephemeral TTS sessions without local gh."""
    def synthesize_batch(self,request,output_dir):
        from .v11_voice_recovery import validate_request
        from .v11_ephemeral_client import collect,recover
        identity=validate_request(request)
        root=Path(output_dir).resolve();root.mkdir(parents=True,exist_ok=True,mode=0o700)
        locked=root/"connector_request.json"
        raw=canonical(request)
        if locked.exists() and locked.read_bytes()!=raw:raise RuntimeError("LOCKED_VOICE_REQUEST_CHANGED")
        if not locked.exists():write_private(locked,raw)
        sessions=root/"connector_sessions";sessions.mkdir(exist_ok=True,mode=0o700)
        recovered=[]
        for session in sorted(sessions.iterdir()):
            if not session.is_dir() or not re.fullmatch(r"[a-f0-9]{32}",session.name):continue
            encrypted=session/"result.enc.json"
            if not encrypted.is_file():continue
            subset=json.loads((session/"locked_request.json").read_text())
            recover(subset,json.loads(encrypted.read_text()),session)
            recovered.append(session)
        result=collect(request,recovered,root/"combined")
        if result["status"]=="COMPLETE":
            return {**result,"manifest":json.loads((root/"combined/manifest.json").read_text()),"transport":"connector_ephemeral"}
        write_private(root/"missing_request.json",canonical(result["missing_request"]))
        raise RuntimeError("V11_CONNECTOR_VOICE_PENDING:"+identity)
