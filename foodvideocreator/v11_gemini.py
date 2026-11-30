"""Real Gemini media client. All input is private runtime data, never GitHub source."""
from __future__ import annotations
import json
import os
import time
import subprocess
from .v11_gemini_resilience import Checkpoint,request_key,pace,retry_delay,deferred,status_code,rate_event
from pathlib import Path

class GeminiJSON:
    def __init__(self, model=None, *, max_calls=None):
        self.model=model or os.getenv("FVC_ANALYZE_MODEL","gemini-2.5-flash")
        self.max_calls=int(max_calls or os.getenv("FVC_MAX_API_CALLS","1500"))
        self.calls=0
        if not 0<self.max_calls<=10000:raise ValueError("invalid API call budget")
        self.remote_spool=os.getenv("FVC_GEMINI_REMOTE_SPOOL","").strip()
        self.cache_root=os.getenv("FVC_GEMINI_CHECKPOINT","").strip()
        self.cache=Checkpoint(self.cache_root) if self.cache_root else None
        self.cache_hits=0
        self.pending=None
        self.min_interval=float(os.getenv("FVC_GEMINI_MIN_INTERVAL","2"))
        self.retry_wait=float(os.getenv("FVC_GEMINI_RETRY_WAIT","45"))
        self.rate_floor=float(os.getenv("FVC_GEMINI_RATE_FLOOR","0"))
        if not 0<=self.min_interval<=60 or not 0<=self.retry_wait<=600 or not 0<=self.rate_floor<=120:raise ValueError("invalid rate-limit budget")
        if self.remote_spool:return
        from importlib.metadata import version
        if version("google-genai")!="2.25.0":
            raise RuntimeError("V11_GEMINI_SDK_VERSION_MISMATCH")
        from google import genai
        from google.genai import types
        key=os.getenv("GEMINI_API_KEY","").strip()
        if not key: raise RuntimeError("GEMINI_API_KEY_REQUIRED")
        self.model=model or os.getenv("FVC_ANALYZE_MODEL","gemini-2.5-flash")
        self.client=genai.Client(api_key=key,http_options=types.HttpOptions(timeout=120000))
        self.types=types
        self.max_calls=int(max_calls or os.getenv("FVC_MAX_API_CALLS","1500"))
        self.calls=0
        if not 0<self.max_calls<=10000: raise ValueError("invalid API call budget")
    def part(self,data,mime):
        if self.remote_spool:return (bytes(data),mime)
        return self.types.Part.from_bytes(data=data,mime_type=mime)
    def image(self,path):
        import io
        from PIL import Image
        with Image.open(path) as im:
            im.load(); buf=io.BytesIO(); im.convert("RGB").save(buf,format="JPEG",quality=91)
        return self.part(buf.getvalue(),"image/jpeg")
    def remember(self):
        # Only callers that completed all structural/semantic checks may commit.
        if self.pending and self.cache:
            self.cache.put(*self.pending)
        self.pending=None
    def ask(self,prompt,parts=(),*,search=False,checkpoint=False):
        self.pending=None
        parts=list(parts)
        key=request_key(self.model,prompt,parts,search) if checkpoint and self.cache else None
        if key:
            found=self.cache.get(key)
            if found is not None:
                self.cache_hits+=1
                return found
        from .v11_chat_route import native_enabled,native_ask
        # Text-only primary editorial requests use the chat host. Keep review
        # model and every actual media request on the independent Gemini route.
        if native_enabled() and self.model==os.getenv("FVC_ANALYZE_MODEL","gemini-2.5-flash") and self.model!=os.getenv("FVC_INSPECT_MODEL","gemini-3-flash-preview") and not search and not checkpoint and all(isinstance(p,str) for p in parts):
            return native_ask(prompt,parts)
        if self.remote_spool:
            if self.calls>=self.max_calls:raise RuntimeError("GEMINI_CALL_BUDGET_EXHAUSTED")
            self.calls+=1
            from .v11_remote_gemini import ask
            data=ask(self.model,prompt,parts,search,self.remote_spool)
            if key:
                import copy
                self.pending=(key,copy.deepcopy(data))
            return data
        remaining=self.retry_wait
        for attempt in range(3):
            if self.calls>=self.max_calls: raise RuntimeError("GEMINI_CALL_BUDGET_EXHAUSTED")
            self.calls+=1
            pace(self.cache_root,self.min_interval)
            try:
                config={"temperature":0,"max_output_tokens":24576}
                if search: config["tools"]=[self.types.Tool(google_search=self.types.GoogleSearch())]
                else: config["response_mime_type"]="application/json"
                resp=self.client.models.generate_content(model=self.model,contents=[prompt,*parts],
                    config=self.types.GenerateContentConfig(**config))
                s=(resp.text or "").strip()
                if s.startswith(chr(96)*3):
                    s=s.split("\n",1)[1].rsplit(chr(96)*3,1)[0].strip()
                data=json.loads(s)
                if not isinstance(data,dict): raise ValueError("object required")
                if search:
                    meta=resp.candidates[0].grounding_metadata
                    if not meta or not meta.grounding_chunks or not meta.grounding_supports:
                        raise RuntimeError("GEMINI_SEARCH_EVIDENCE_MISSING")
                    data["_grounding"]=meta.model_dump(mode="json",exclude_none=True)
                if key:
                    import copy
                    self.pending=(key,copy.deepcopy(data))
                return data
            except Exception as exc:
                # API errors may contain private prompt or key: never log their body.
                status=status_code(exc)
                code=deferred(exc)
                if code:
                    delay=retry_delay(exc,attempt,remaining,self.rate_floor) if attempt<2 else None
                    rate_event(self.cache_root,self.model,exc,attempt,delay,remaining)
                    if delay is None:raise RuntimeError(code) from None
                    time.sleep(delay);remaining-=delay;continue
                if status in (400,401,403,404) or attempt==2:
                    raise RuntimeError("GEMINI_MEDIA_REQUEST_FAILED:"+type(exc).__name__+":"+str(status)) from None
                time.sleep(1+attempt*2)
        raise RuntimeError("GEMINI_MEDIA_REQUEST_FAILED")
    def overview(self,path,work):
        """Actual video overview for global semantic QA; never used as full-frame coverage."""
        p=Path(work); p.mkdir(parents=True,exist_ok=True)
        name="overview_"+__import__("hashlib").sha256(str(Path(path).resolve()).encode()).hexdigest()[:12]+".mp4"
        out=p/name
        subprocess.run(["ffmpeg","-v","error","-xerror","-y","-i",str(path),"-vf",
            "fps=3,scale=480:854:force_original_aspect_ratio=decrease:force_divisible_by=2",
            "-c:v","libx264","-preset","fast","-crf","30","-c:a","aac","-b:a","48k","-movflags","+faststart",str(out)],check=True)
        if out.stat().st_size>18*1024*1024: raise RuntimeError("GEMINI_OVERVIEW_TOO_LARGE")
        return self.part(out.read_bytes(),"video/mp4")
