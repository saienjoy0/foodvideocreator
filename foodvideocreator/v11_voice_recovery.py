"""Reusable, bounded Gemini TTS recovery for locked scripts.

Job directory and request must be private. This module never pushes input text
or WAVs to GitHub and never logs provider stderr (which may contain user data).
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import wave
from pathlib import Path

MODELS = ("gemini-3.8-flash-lite-tts", "gemini-3.8-flash-tts",
          "gemini-3.1-flash-tts-preview", "gemini-2.5-flash-preview-tts")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def file_hash(path):
    with open(path,"rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()


def save(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2),encoding="utf-8")
    tmp.replace(path)


def validate_request(req):
    if not isinstance(req,dict):
        raise ValueError("invalid request")
    profile=req["profile"]
    if not isinstance(profile,dict) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,39}",profile.get("voice_name","")):
        raise ValueError("voice_name required")
    if not isinstance(profile.get("style"),str) or not profile["style"].strip():
        raise ValueError("locked delivery style required")
    if profile.get("model",MODELS[0]) not in MODELS:
        raise ValueError("unsupported TTS model")
    lines=req["lines"]
    if not isinstance(lines,list) or not lines or len(lines)>500:
        raise ValueError("invalid lines")
    ids=set()
    for line in lines:
        lid=line["id"]; text=line["text"]
        if not isinstance(lid,str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}",lid) or lid in ids:
            raise ValueError("invalid/duplicate line id")
        ids.add(lid)
        if not isinstance(text,str) or not text or text!=text.strip() or len(text)>24000:
            raise ValueError("invalid exact speech line")
    return digest(canonical({"profile":profile,"lines":lines}))


def wav_info(path):
    try:
        with wave.open(str(path),"rb") as f:
            n=f.getnframes()
            if (f.getnchannels(),f.getsampwidth(),f.getframerate(),f.getcomptype())!=(1,2,24000,"NONE"):
                return None
            if n<1200 or n>24000*180:
                return None
            pcm=f.readframes(n)
            if len(pcm)!=n*2 or not any(pcm):
                return None
        return {"sha256":file_hash(path),"frames":n,"seconds":n/24000}
    except (OSError, EOFError, wave.Error):
        return None


def run_recovery(req, output_dir, provider, *, timeout=90, max_seconds=1200, attempts_per_line=4, env=None):
    identity=validate_request(req)
    if not 0<timeout<=300 or not 0<max_seconds<=3600 or not 1<=attempts_per_line<=len(MODELS):
        raise ValueError("invalid bounded retry settings")
    root=Path(output_dir).resolve(); root.mkdir(parents=True,exist_ok=True)
    state_path=root/"manifest.json"
    state={"request_sha256":identity,"status":"RUNNING","success":{},"failed":{}}
    if state_path.exists():
        state=json.loads(state_path.read_text(encoding="utf-8"))
        if state.get("request_sha256")!=identity:
            raise ValueError("locked script/voice changed; use a new job directory")
    profile=req["profile"]
    preferred=profile.get("model",MODELS[0])
    successful_models=[v["model"] for v in state["success"].values() if v.get("model") in MODELS]
    ranked=list(dict.fromkeys(successful_models[-1:]+[preferred]+list(MODELS)))
    deadline=time.monotonic()+max_seconds
    state["status"]="RUNNING"; state["failed"]={}; save(state_path,state)
    for line in req["lines"]:
        lid=line["id"]; text=line["text"]; path=root/(lid+".wav")
        old=state["success"].get(lid)
        info=wav_info(path)
        if old and info and old.get("sha256")==info["sha256"] and old.get("text_sha256")==digest(text.encode("utf-8")):
            continue
        state["success"].pop(lid,None)
        path.unlink(missing_ok=True)
        error="RETRY_BUDGET_EXHAUSTED"
        for model in ranked[:attempts_per_line]:
            remaining=deadline-time.monotonic()
            if remaining<=1:
                error="JOB_DEADLINE"; break
            tmp=root/(lid+".pending.wav"); tmp.unlink(missing_ok=True)
            payload={"text":text,"output_path":str(tmp),"profile":dict(profile,model=model)}
            try:
                proc=subprocess.run(provider,input=json.dumps(payload,ensure_ascii=False),text=True,
                                    capture_output=True,timeout=min(timeout,remaining),env=env)
            except subprocess.TimeoutExpired:
                error="TIMEOUT:"+model; tmp.unlink(missing_ok=True)
                continue
            if proc.returncode:
                err=(proc.stderr or "").lower()
                if "api_key_invalid" in err or "monthly spending cap" in err or "api key not valid" in err:
                    error="CREDENTIAL_OR_SPENDING_CAP"
                    tmp.unlink(missing_ok=True); break
                error="PROVIDER_ERROR:"+model
                tmp.unlink(missing_ok=True); continue
            info=wav_info(tmp)
            if info is None:
                error="INVALID_WAV:"+model; tmp.unlink(missing_ok=True); continue
            try:
                meta=json.loads(proc.stdout)
                if meta.get("provider")!="gemini" or meta.get("model")!=model or meta.get("voice_name")!=profile["voice_name"]:
                    raise ValueError("provider identity mismatch")
            except (ValueError,AttributeError):
                error="PROVIDER_IDENTITY_MISMATCH"; tmp.unlink(missing_ok=True); continue
            tmp.replace(path)
            state["success"][lid]={**info,"model":model,"text_sha256":digest(text.encode("utf-8"))}
            error=None
            ranked=[model]+[m for m in ranked if m!=model]
            break
        if error:
            state["failed"][lid]=error
        save(state_path,state)
        if error in ("CREDENTIAL_OR_SPENDING_CAP","JOB_DEADLINE"):
            break
    complete=all(x["id"] in state["success"] for x in req["lines"])
    state["status"]="COMPLETE" if complete else "BLOCKED"
    state["missing"]=[x["id"] for x in req["lines"] if x["id"] not in state["success"]]
    save(state_path,state)
    return state


def main(argv=None):
    p=argparse.ArgumentParser()
    p.add_argument("request")
    p.add_argument("output")
    p.add_argument("--timeout",type=int,default=90)
    p.add_argument("--max-seconds",type=int,default=1200)
    a=p.parse_args(argv)
    from importlib.metadata import version
    if version("google-genai")!="2.25.0":
        raise RuntimeError("GEMINI_SDK_VERSION_MISMATCH")
    if not os.getenv("GEMINI_API_KEY","").strip():
        raise RuntimeError("GEMINI_API_KEY_REQUIRED")
    provider=[sys.executable,str(Path(__file__).resolve().parents[1]/"examples"/"gemini_voice_command.py")]
    result=run_recovery(json.loads(Path(a.request).read_text(encoding="utf-8")),a.output,provider,
                        timeout=a.timeout,max_seconds=a.max_seconds)
    # Counts only: no approved text, audio, keys or provider responses in logs.
    print(json.dumps({"status":result["status"],"generated":len(result["success"]),"missing":len(result["missing"])}))
    return 0 if result["status"]=="COMPLETE" else 2


if __name__=="__main__":
    raise SystemExit(main())
