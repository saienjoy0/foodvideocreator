"""Bounded encrypted media bundles for an ephemeral GitHub worker.

Public repository receives ciphertext only. No plaintext file, name, prompt,
transcript or request key is placed in Git or Actions artifacts. Ciphertext in
Git history may remain publicly retrievable; use only cleared media.
"""
from __future__ import annotations
import hashlib
import io
import json
import re
import secrets
import zipfile
from pathlib import Path
from .v11_voice_transport import crypto,b64,unb64,aad,write_private

INPUT_MAX=32*1024*1024
OUTPUT_MAX=160*1024*1024
CHUNK=384*1024
MAX_FILES=80

def digest(data):return hashlib.sha256(data).hexdigest()

def safe_name(name):
    if not isinstance(name,str) or not re.fullmatch(r"[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*\.[A-Za-z0-9]+",name) or len(name)>150:
        raise ValueError("MEDIA_BUNDLE_UNSAFE_NAME")
    return name

def pack(files,metadata,limit):
    if not isinstance(metadata,dict) or len(files)>MAX_FILES or "manifest.json" in files:raise ValueError("MEDIA_BUNDLE_INVALID")
    buf=io.BytesIO(); total=0; entries={}
    with zipfile.ZipFile(buf,"w",zipfile.ZIP_DEFLATED,compresslevel=3) as z:
        for name,path in sorted(files.items()):
            safe_name(name);p=Path(path)
            if not p.is_file() or p.is_symlink():raise ValueError("MEDIA_BUNDLE_INVALID_FILE")
            total+=p.stat().st_size
            if total>limit:raise ValueError("MEDIA_BUNDLE_TOO_LARGE")
            data=p.read_bytes()
            entries[name]={"sha256":digest(data),"size":len(data)}
            z.writestr(name,data)
        manifest=json.dumps({"version":1,"metadata":metadata,"files":entries},ensure_ascii=False).encode()
        if len(manifest)>1024*1024 or total+len(manifest)>limit:raise ValueError("MEDIA_BUNDLE_TOO_LARGE")
        z.writestr("manifest.json",manifest)
    if buf.tell()>limit:raise ValueError("MEDIA_BUNDLE_TOO_LARGE")
    return buf.getvalue()

def unpack(data,root,limit):
    if len(data)>limit:raise ValueError("MEDIA_BUNDLE_TOO_LARGE")
    root=Path(root);root.mkdir(parents=True,exist_ok=False,mode=0o700)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names=z.namelist()
        if len(names)>MAX_FILES+1 or len(names)!=len(set(names)) or "manifest.json" not in names:
            raise ValueError("MEDIA_BUNDLE_INVALID")
        if sum(x.file_size for x in z.infolist())>limit:raise ValueError("MEDIA_BUNDLE_TOO_LARGE")
        if z.getinfo("manifest.json").file_size>1024*1024:raise ValueError("MEDIA_MANIFEST_TOO_LARGE")
        m=json.loads(z.read("manifest.json"))
        if m.get("version")!=1 or not isinstance(m.get("metadata"),dict) or set(m["files"])!=set(names)-{"manifest.json"}:
            raise ValueError("MEDIA_MANIFEST_MISMATCH")
        for name,entry in m["files"].items():
            safe_name(name);data=z.read(name)
            if len(data)!=entry["size"] or digest(data)!=entry["sha256"]:raise ValueError("MEDIA_FILE_HASH_MISMATCH")
            dest=root/name;dest.parent.mkdir(parents=True,exist_ok=True)
            write_private(dest,data)
    return m

def verify_session(session,job,run_id,head_sha):
    aad(job,"media-session")
    if session.get("version")!=1 or session.get("job")!=job or str(session.get("run_id"))!=str(run_id) or session.get("head_sha")!=head_sha:
        raise ValueError("MEDIA_SESSION_IDENTITY_MISMATCH")
    public=session["public_pem"].encode()
    if digest(public)!=session["public_sha256"]:raise ValueError("MEDIA_PUBLIC_KEY_HASH_MISMATCH")
    return public

def seal_input(data,session,job,run_id,head_sha):
    if not 0<len(data)<=INPUT_MAX:raise ValueError("MEDIA_BUNDLE_TOO_LARGE")
    public=verify_session(session,job,run_id,head_sha)
    hashes,serialization,_,padding,AESGCM=crypto()
    key=AESGCM.generate_key(bit_length=256);nonce=secrets.token_bytes(12)
    enc=serialization.load_pem_public_key(public).encrypt(key,padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),algorithm=hashes.SHA256(),label=aad(job,"media-key")))
    ct=AESGCM(key).encrypt(nonce,data,aad(job,"media-input"))
    chunks=[ct[i:i+CHUNK] for i in range(0,len(ct),CHUNK)]
    header={"version":1,"job":job,"run_id":str(run_id),"head_sha":head_sha,"key":b64(enc),"nonce":b64(nonce),
            "ciphertext_sha256":digest(ct),"chunks":[{"sha256":digest(c),"size":len(c)} for c in chunks]}
    return header,chunks,key

def open_input(header,chunks,private,job,run_id,head_sha):
    aad(job,"media-session")
    if header.get("version")!=1 or header.get("job")!=job or str(header.get("run_id"))!=str(run_id) or header.get("head_sha")!=head_sha:
        raise ValueError("MEDIA_REQUEST_IDENTITY_MISMATCH")
    entries=header["chunks"]
    if not 1<=len(entries)<=((INPUT_MAX+16+CHUNK-1)//CHUNK) or len(chunks)!=len(entries):
        raise ValueError("MEDIA_CHUNK_COUNT")
    for data,m in zip(chunks,entries):
        if not 0<len(data)<=CHUNK or len(data)!=m["size"] or digest(data)!=m["sha256"]:
            raise ValueError("MEDIA_CHUNK_HASH_MISMATCH")
    ct=b"".join(chunks)
    if len(ct)>INPUT_MAX+16 or digest(ct)!=header["ciphertext_sha256"]:raise ValueError("MEDIA_CIPHERTEXT_HASH_MISMATCH")
    hashes,serialization,_,padding,AESGCM=crypto()
    key=serialization.load_pem_private_key(private,password=None).decrypt(unb64(header["key"]),padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),algorithm=hashes.SHA256(),label=aad(job,"media-key")))
    raw=AESGCM(key).decrypt(unb64(header["nonce"]),ct,aad(job,"media-input"))
    return raw,key

def seal_output(data,job,key):
    if not 0<len(data)<=OUTPUT_MAX:raise ValueError("MEDIA_OUTPUT_TOO_LARGE")
    *_,AESGCM=crypto();nonce=secrets.token_bytes(12)
    return b"TICMED1"+nonce+AESGCM(key).encrypt(nonce,data,aad(job,"media-output"))

def open_output(data,job,key):
    if not data.startswith(b"TICMED1") or not 35<=len(data)<=OUTPUT_MAX+35:raise ValueError("MEDIA_OUTPUT_INVALID")
    *_,AESGCM=crypto()
    return AESGCM(key).decrypt(data[7:19],data[19:],aad(job,"media-output"))
