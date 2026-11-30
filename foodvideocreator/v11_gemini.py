"""Real Gemini media client. All input is private runtime data, never GitHub source."""
from __future__ import annotations
import json
import os
import time
import subprocess
from pathlib import Path

class GeminiJSON:
    def __init__(self, model=None, *, max_calls=None):
        self.model=model or os.getenv("FVC_ANALYZE_MODEL","gemini-2.5-flash")
        self.max_calls=int(max_calls or os.getenv("FVC_MAX_API_CALLS","1500"))
        self.calls=0
        if not 0<self.max_calls<=10000:raise ValueError("invalid API call budget")
        self.remote_spool=os.getenv("FVC_GEMINI_REMOTE_SPOOL","").strip()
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
    def ask(self,prompt,parts=(),*,search=False):
        if self.remote_spool:
            if self.calls>=self.max_calls:raise RuntimeError("GEMINI_CALL_BUDGET_EXHAUSTED")
            self.calls+=1
            from .v11_remote_gemini import ask
            return ask(self.model,prompt,parts,search,self.remote_spool)
        for attempt in range(3):
            if self.calls>=self.max_calls: raise RuntimeError("GEMINI_CALL_BUDGET_EXHAUSTED")
            self.calls+=1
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
                return data
            except Exception as exc:
                # API errors may contain private prompt or key: never log their body.
                status=getattr(exc,"code",None)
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
