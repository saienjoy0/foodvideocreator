"""Upload-first transport. No runner private key or API credential is persisted.

An immutable encrypted payload is independent of runner attempt. After all
chunks are published, an ephemeral runner key seals only its 32-byte AES key.
A fresh runner attempt requires only a new tiny key envelope, never reupload
of the ciphertext. Private client state must remain accessible to the host.
"""
from __future__ import annotations
import base64, hashlib, json, os, re, secrets
from pathlib import Path
from .v11_voice_transport import crypto,aad,b64,unb64
from .v11_media_transport import INPUT_MAX,pack,verify_session,digest
from .v11_gemini_resilience import atomic,canonical

CHUNK=192*1024
MAX_CHUNKS=(INPUT_MAX+16+CHUNK-1)//CHUNK
HEX=re.compile(r"[a-f0-9]{64}")

def blob_sha(raw):
    return hashlib.sha1(b"blob "+str(len(raw)).encode()+b"\0"+raw).hexdigest()

def header_bytes(header):return canonical(header)

def validate(header,job):
    aad(job,"media-v3")
    if header.get("version")!=3 or header.get("job")!=job or not HEX.fullmatch(header.get("ciphertext_sha256","")):
        raise ValueError("V3_HEADER_IDENTITY")
    rows=header["chunks"]
    if not 1<=len(rows)<=MAX_CHUNKS or len(unb64(header["nonce"]))!=12:
        raise ValueError("V3_HEADER_BOUNDS")
    if any(type(r.get("size")) is not int or not 0<r["size"]<=CHUNK or not HEX.fullmatch(r.get("sha256","")) for r in rows):
        raise ValueError("V3_CHUNK_BOUNDS")
    if any(r["size"]!=CHUNK for r in rows[:-1]) or sum(r["size"] for r in rows)>INPUT_MAX+16:
        raise ValueError("V3_PAYLOAD_BOUNDS")
    return rows

def prepare(files,meta,job,root):
    if meta.get("authorized") is not True:raise RuntimeError("AUTHORIZED_MEDIA_REQUIRED")
    aad(job,"media-v3")
    root=Path(root).resolve();root.mkdir(parents=True,exist_ok=True,mode=0o700)
    if any((p/".git").exists() for p in (root,*root.parents)):raise RuntimeError("PRIVATE_ROOT_REQUIRED")
    root.chmod(0o700)
    record={"job":job,"operation":meta["operation"],"metadata":meta,"sources":{n:{"path":str(Path(p).resolve()),"sha256":digest(Path(p).read_bytes()),"size":Path(p).stat().st_size} for n,p in files.items()}}
    record_file=root/"client.json"
    if (root/"header.json").exists():
        if json.loads(record_file.read_text())!=record:raise RuntimeError("V3_SOURCE_CHANGED")
        verify_local(root)
        return {"job":job,"chunks":len(json.loads((root/"header.json").read_text())["chunks"]),"reused":True}
    # No header is published until all private files exist. If interrupted
    # before that point, create a fresh key/nonce and overwrite incomplete files.
    raw=pack(files,meta,INPUT_MAX)
    if any(digest(Path(p).read_bytes())!=record["sources"][n]["sha256"] for n,p in files.items()):raise RuntimeError("V3_SOURCE_CHANGED")
    *_,AES=crypto()
    key=AES.generate_key(bit_length=256);nonce=secrets.token_bytes(12)
    ct=AES(key).encrypt(nonce,raw,aad(job,"media-v3-input"))
    chunks=[ct[i:i+CHUNK] for i in range(0,len(ct),CHUNK)]
    header={"version":3,"job":job,"nonce":b64(nonce),"ciphertext_sha256":digest(ct),
            "chunks":[{"size":len(c),"sha256":digest(c)} for c in chunks]}
    atomic(root/"request.key",key)
    atomic(record_file,canonical(record))
    for i,c in enumerate(chunks):atomic(root/f"part_{i:04d}.b64",base64.b64encode(c))
    atomic(root/"header.json",header_bytes(header))
    verify_local(root)
    return {"job":job,"chunks":len(chunks),"ciphertext_bytes":len(ct),"reused":False}

def verify_chunks(header,chunks,job):
    rows=validate(header,job)
    if len(chunks)!=len(rows):raise RuntimeError("V3_INCOMPLETE_TRANSFER")
    for c,r in zip(chunks,rows):
        if len(c)!=r["size"] or digest(c)!=r["sha256"]:raise RuntimeError("V3_CHUNK_HASH")
    ct=b"".join(chunks)
    if digest(ct)!=header["ciphertext_sha256"]:raise RuntimeError("V3_CIPHERTEXT_HASH")
    return ct

def verify_local(root):
    root=Path(root);h=json.loads((root/"header.json").read_text())
    rows=validate(h,h["job"])
    ct=verify_chunks(h,[base64.b64decode((root/f"part_{i:04d}.b64").read_bytes(),validate=True) for i in range(len(rows))],h["job"])
    key=(root/"request.key").read_bytes()
    *_,AES=crypto()
    AES(key).decrypt(unb64(h["nonce"]),ct,aad(h["job"],"media-v3-input"))
    return h

def handoff(root,*,authorized=False):
    if not authorized:raise RuntimeError("PUBLIC_CIPHERTEXT_TRANSFER_CONSENT_REQUIRED")
    root=Path(root);h=verify_local(root)
    out=root/"handoff_v3";out.mkdir(exist_ok=True,mode=0o700)
    names=[f"part_{i:04d}.b64" for i in range(len(h["chunks"]))]+["header.json"]
    rows=[]
    for name in names:
        raw=(root/name).read_bytes()
        fmt="exact_json" if name=="header.json" else "base64_lines"
        path=out/(name+".txt")
        atomic(path,raw if fmt=="exact_json" else b"\n".join(raw[i:i+1024] for i in range(0,len(raw),1024)))
        rows.append({"name":name,"path":str(path),"bytes":len(raw),"git_blob_sha":blob_sha(raw),"format":fmt})
    result={"job":h["job"],"header_sha256":digest(header_bytes(h)),"files":rows}
    atomic(out/"index.json",canonical(result))
    return result

class Progress:
    """Durable exact blob receipts; caller must revalidate remote objects."""
    def __init__(self,root):
        self.root=Path(root);self.index=json.loads((self.root/"handoff_v3/index.json").read_text())
        self.file=self.root/"transfer_progress.json"
        self.state=json.loads(self.file.read_text()) if self.file.exists() else {"job":self.index["job"],"header_sha256":self.index["header_sha256"],"verified":{}}
        if any(self.state.get(k)!=self.index[k] for k in ("job","header_sha256")):raise RuntimeError("V3_PROGRESS_IDENTITY")
        expected={x["name"]:x["git_blob_sha"] for x in self.index["files"]}
        if any(expected.get(k)!=v for k,v in self.state["verified"].items()):raise RuntimeError("V3_PROGRESS_HASH")
    def record(self,name,remote_sha):
        expected={x["name"]:x["git_blob_sha"] for x in self.index["files"]}
        if expected.get(name)!=remote_sha:raise RuntimeError("V3_REMOTE_BLOB_HASH")
        self.state["verified"][name]=remote_sha;atomic(self.file,canonical(self.state))
    def pending(self):return [r for r in self.index["files"] if self.state["verified"].get(r["name"])!=r["git_blob_sha"]]
    def ready(self):
        if self.pending():raise RuntimeError("V3_INCOMPLETE_TRANSFER")
        return {"version":3,"job":self.index["job"],"header_sha256":self.index["header_sha256"]}

def wrap_key(root,session,run_id,head_sha,attempt):
    root=Path(root);h=verify_local(root);job=h["job"]
    public=verify_session(session,job,run_id,head_sha)
    if type(attempt) is not int or not 1<=attempt<=10:raise ValueError("V3_ATTEMPT")
    identity={"version":3,"job":job,"run_id":str(run_id),"head_sha":head_sha,"attempt":attempt,
              "public_sha256":session["public_sha256"],"header_sha256":digest(header_bytes(h))}
    hashes,ser,_,pad,_=crypto()
    label=aad(job,"media-v3-key")+canonical(identity)
    wrapped=ser.load_pem_public_key(public).encrypt((root/"request.key").read_bytes(),pad.OAEP(mgf=pad.MGF1(hashes.SHA256()),algorithm=hashes.SHA256(),label=label))
    return {**identity,"key":b64(wrapped)}

def open_payload(header,chunks,envelope,session,private,job,run_id,head_sha,attempt):
    ct=verify_chunks(header,chunks,job)
    public=verify_session(session,job,run_id,head_sha)
    ident={"version":3,"job":job,"run_id":str(run_id),"head_sha":head_sha,"attempt":attempt,
           "public_sha256":digest(public),"header_sha256":digest(header_bytes(header))}
    if any(envelope.get(k)!=v for k,v in ident.items()) or set(envelope)!=set(ident)|{"key"}:
        raise RuntimeError("V3_KEY_IDENTITY")
    hashes,ser,_,pad,AES=crypto()
    key=ser.load_pem_private_key(private,password=None).decrypt(unb64(envelope["key"]),pad.OAEP(mgf=pad.MGF1(hashes.SHA256()),algorithm=hashes.SHA256(),label=aad(job,"media-v3-key")+canonical(ident)))
    return AES(key).decrypt(unb64(header["nonce"]),ct,aad(job,"media-v3-input")),key

def restore_smoke(result,root):
    from .v11_media_transport import open_output,unpack,OUTPUT_MAX
    import tempfile
    root=Path(root);record=json.loads((root/"client.json").read_text())
    if record["operation"]!="transport_smoke":raise RuntimeError("V3_SMOKE_OPERATION")
    src=record["sources"]["fixture.bin"]
    if digest(Path(src["path"]).read_bytes())!=src["sha256"]:raise RuntimeError("V3_SOURCE_CHANGED")
    raw=open_output(Path(result).read_bytes(),record["job"],(root/"request.key").read_bytes())
    with tempfile.TemporaryDirectory(dir=root) as t:
        folder=Path(t)/"result";m=unpack(raw,folder,OUTPUT_MAX)
        expect={"operation":"transport_smoke","status":"TRANSPORT_PASS","input_files":{"fixture.bin":{"sha256":src["sha256"],"size":src["size"]}}}
        if m["metadata"]!=expect or set(m["files"])!={"transport.json"}:raise RuntimeError("V3_RESULT_IDENTITY")
        report=json.loads((folder/"transport.json").read_text())
        if report!={"status":"TRANSPORT_PASS","sha256":src["sha256"],"size":src["size"]}:raise RuntimeError("V3_SMOKE_RESULT")
        return report

def main():
    import argparse
    p=argparse.ArgumentParser();p.add_argument("mode",choices=["prepare","handoff","record","ready","wrap","restore"])
    p.add_argument("root");p.add_argument("args",nargs="*");p.add_argument("--authorized",action="store_true")
    a=p.parse_args();root=Path(a.root)
    if a.mode=="prepare":
        job,operation,*paths=a.args
        if operation=="transport_smoke":
            files={"fixture.bin":Path(paths[0]).resolve()};meta={"operation":operation,"authorized":a.authorized}
        elif operation=="stage00":
            files={f"source_{i:03d}{Path(x).suffix.lower()}":Path(x).resolve() for i,x in enumerate(paths)}
            if not files or any(not re.fullmatch(r"source_[0-9]{3}\.(mp4|mov|mkv|webm|avi|m4v)",n) for n in files):raise ValueError("MEDIA_SOURCE_REQUIRED")
            meta={"operation":operation,"authorized":a.authorized,"sources":list(files)}
        elif operation=="gemini_json":
            from .v11_remote_gemini import MODELS,MIMES
            req=Path(paths[0]).resolve();spec=json.loads(req.read_text())
            if spec.get("version")!=1 or spec.get("model") not in MODELS:raise ValueError("REMOTE_GEMINI_REQUEST_INVALID")
            files={"request.json":req}
            for part in spec["parts"]:
                if "file" not in part:continue
                n=part["file"]
                if not re.fullmatch(r"part_[0-9]{3}\.(jpg|png|wav|mp4)",n) or n in files or part["mime"] not in MIMES or not n.endswith(MIMES[part["mime"]]) or digest((req.parent/n).read_bytes())!=part["sha256"]:raise ValueError("REMOTE_GEMINI_PART_INVALID")
                files[n]=req.parent/n
            meta={"operation":operation,"authorized":a.authorized}
        else:raise ValueError("operation")
        result=prepare(files,meta,job,root)
    elif a.mode=="handoff":result=handoff(root,authorized=a.authorized)
    elif a.mode=="record":
        progress=Progress(root);progress.record(*a.args);result={"pending":len(progress.pending())}
    elif a.mode=="ready":result=Progress(root).ready()
    elif a.mode=="wrap":
        session,rid,head,attempt=a.args
        result=wrap_key(root,json.loads(Path(session).read_text()),rid,head,int(attempt))
        atomic(root/"key_envelope.json",canonical(result))
        result={"job":result["job"],"run_id":rid,"attempt":int(attempt)}
    else:
        from .v11_media_client import restore
        result=restore_smoke(a.args[0],root) if json.loads((root/"client.json").read_text())["operation"]=="transport_smoke" else restore(a.args[0],root)
    print(json.dumps(result,ensure_ascii=False))
if __name__=="__main__":main()
