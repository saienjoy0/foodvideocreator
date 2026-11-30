"""Private, exact-request Gemini checkpoints and bounded rate-limit handling."""
from __future__ import annotations
import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path

VERSION=1
MAX_CACHE_BYTES=16*1024*1024
MAX_ENTRIES=4000
MAX_ENTRY_BYTES=1024*1024
HEX=re.compile(r"[a-f0-9]{64}")

def canonical(x):
    return json.dumps(x,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False).encode()

def digest(data):return hashlib.sha256(data).hexdigest()

def request_key(model,prompt,parts,search):
    """Never key on filenames, sample times, or approximate image similarity."""
    rows=[]
    for p in parts:
        if isinstance(p,str):rows.append({"text":p});continue
        if isinstance(p,tuple):
            data,mime=p
        else:
            inline=getattr(p,"inline_data",None)
            data=getattr(inline,"data",None);mime=getattr(inline,"mime_type",None)
        if not isinstance(data,bytes) or not isinstance(mime,str):
            return None
        rows.append({"sha256":digest(data),"mime":mime,"bytes":len(data)})
    return digest(canonical({"version":VERSION,"sdk":"2.25.0","model":model,"prompt":prompt,
                             "parts":rows,"search":search,"temperature":0,"max_output_tokens":24576}))

def atomic(path,data):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    fd,name=tempfile.mkstemp(dir=path.parent,prefix=".tic-")
    try:
        with os.fdopen(fd,"wb") as f:f.write(data);f.flush();os.fsync(f.fileno())
        os.replace(name,path)
    finally:
        if os.path.exists(name):os.unlink(name)

class Checkpoint:
    def __init__(self,root):
        self.root=Path(root).resolve();self.root.mkdir(parents=True,exist_ok=True,mode=0o700)
    def get(self,key):
        if not key or not HEX.fullmatch(key):return None
        path=self.root/(key+".json")
        if not path.is_file():return None
        if path.is_symlink() or path.stat().st_size>MAX_ENTRY_BYTES:raise RuntimeError("GEMINI_CHECKPOINT_INVALID")
        x=json.loads(path.read_bytes())
        if x.get("version")!=VERSION or x.get("key")!=key or not isinstance(x.get("response"),dict) or x.get("sha256")!=digest(canonical(x["response"])):
            raise RuntimeError("GEMINI_CHECKPOINT_INVALID")
        return x["response"]
    def put(self,key,response):
        if not key or not HEX.fullmatch(key) or not isinstance(response,dict):return
        raw=canonical({"version":VERSION,"key":key,"response":response,"sha256":digest(canonical(response))})
        if len(raw)>MAX_ENTRY_BYTES:return
        path=self.root/(key+".json")
        if path.exists():
            if canonical(self.get(key))!=canonical(response):raise RuntimeError("GEMINI_CHECKPOINT_CONFLICT")
            return
        existing=list(self.root.glob("*.json"))
        if len(existing)>=MAX_ENTRIES or sum(p.stat().st_size for p in existing)+len(raw)>MAX_CACHE_BYTES-1024*1024:return
        atomic(path,raw)
    def export(self,path,sources):
        entries=[]
        for p in sorted(self.root.glob("*.json")):
            if HEX.fullmatch(p.stem):
                self.get(p.stem);entries.append(json.loads(p.read_bytes()))
        raw=canonical({"version":VERSION,"sources":sources,"entries":entries})
        if len(raw)>MAX_CACHE_BYTES:raise RuntimeError("GEMINI_CHECKPOINT_LIMIT")
        atomic(path,raw)
        return len(entries)
    def restore(self,path,sources):
        p=Path(path)
        if p.stat().st_size>MAX_CACHE_BYTES:raise RuntimeError("GEMINI_CHECKPOINT_LIMIT")
        x=json.loads(p.read_bytes())
        if x.get("version")!=VERSION or x.get("sources")!=sources or not isinstance(x.get("entries"),list) or len(x["entries"])>MAX_ENTRIES:
            raise RuntimeError("GEMINI_CHECKPOINT_SOURCE_MISMATCH")
        keys=set()
        for e in x["entries"]:
            k=e.get("key")
            if not isinstance(k,str) or not HEX.fullmatch(k) or k in keys or e.get("version")!=VERSION or not isinstance(e.get("response"),dict) or e.get("sha256")!=digest(canonical(e["response"])):
                raise RuntimeError("GEMINI_CHECKPOINT_INVALID")
            keys.add(k);self.put(k,e["response"])
        return len(keys)

def status_code(exc):
    try:return int(getattr(exc,"code",None))
    except (TypeError,ValueError):return None

def retry_after(exc):
    # Never print server responses, which can contain private prompts.
    response=getattr(exc,"response",None)
    try:
        value=float(response.headers.get("Retry-After",""))
        if 0<=value<=86400:return value
    except (AttributeError,ValueError,TypeError):pass
    details=getattr(exc,"details",None)
    if isinstance(details,dict):
        details=details.get("details",[])
    if isinstance(details,list):
        for d in details:
            if isinstance(d,dict) and str(d.get("@type","")).endswith("RetryInfo"):
                match=re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)s",str(d.get("retryDelay","")))
                if match:return min(86400,float(match.group(1)))
    return None

def retry_delay(exc,attempt,remaining,rate_floor=0):
    code=status_code(exc)
    if code not in (429,500,502,503,504):return None
    delay=max((10,30,60)[min(attempt,2)],retry_after(exc) or 0,rate_floor*(2**min(attempt,2)) if code==429 else 0)
    return delay if delay<=remaining else None

def deferred(exc):
    code=status_code(exc)
    return "GEMINI_RATE_LIMIT_DEFERRED" if code==429 else "GEMINI_SERVICE_DEFERRED" if code in (500,502,503,504) else None

def pace(root,interval):
    if not root or interval<=0:return
    # Shared between analyzer and inspector subprocesses in one private worker.
    import fcntl
    p=Path(root)/"pace.lock";p.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    with p.open("a+") as f:
        fcntl.flock(f,fcntl.LOCK_EX)
        f.seek(0)
        try:last=float(f.read())
        except ValueError:last=0
        wait=min(interval,max(0,last+interval-time.monotonic()))
        if wait:time.sleep(wait)
        f.seek(0);f.truncate();f.write(str(time.monotonic()));f.flush()


def rate_event(root,model,exc,attempt,delay,remaining):
    """Persist only numeric/allowlisted diagnostics; never store raw API errors."""
    if not root:return
    path=Path(root)/"rate_events.jsonl"
    if path.exists() and path.stat().st_size>=128*1024:return
    code=status_code(exc)
    hint=retry_after(exc)
    event={"model":model if re.fullmatch(r"gemini-[a-z0-9.-]{1,64}",model) else "other",
           "status":code,"attempt":attempt+1,"retry_after_seconds":hint,
           "chosen_delay_seconds":delay,"remaining_wait_seconds":remaining}
    with path.open("a",encoding="utf-8") as f:
        f.write(json.dumps(event,allow_nan=False,separators=(",",":"))+"\n");f.flush();os.fsync(f.fileno())
