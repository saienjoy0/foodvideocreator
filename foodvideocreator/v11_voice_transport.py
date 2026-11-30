"""Encrypted transport for the public GitHub repository.

The public repo only receives ciphertext; the request AES key stays in the
private client workspace and is sealed to a runner RSA key. No plaintext
user script, WAV, or request key goes to GitHub files or Actions artifacts.
"""
from __future__ import annotations
import argparse
import base64
import io
import json
import os
import re
import secrets
import zipfile
from pathlib import Path

def crypto():
    from cryptography.hazmat.primitives import hashes,serialization
    from cryptography.hazmat.primitives.asymmetric import rsa,padding
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    return hashes,serialization,rsa,padding,AESGCM

def b64(b): return base64.b64encode(b).decode("ascii")
def unb64(s): return base64.b64decode(s,validate=True)

def aad(job,kind):
    if not re.fullmatch(r"[a-f0-9]{32}",job): raise ValueError("invalid encrypted job id")
    return ("tic-v11:"+kind+":"+job).encode()

def write_private(path,data):
    path=Path(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    # Private local file, never placed in the repository checkout.
    fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    with os.fdopen(fd,"wb") as f: f.write(data)

def keygen(private_path,public_path):
    _,serialization,rsa,_,_=crypto()
    key=rsa.generate_private_key(public_exponent=65537,key_size=3072)
    write_private(private_path,key.private_bytes(serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
    Path(public_path).write_bytes(key.public_key().public_bytes(
        serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo))

def seal_request(request,public_pem,*,job=None):
    from .v11_voice_recovery import validate_request
    validate_request(request)
    hashes,serialization,_,padding,AESGCM=crypto()
    job=secrets.token_hex(16) if job is None else job
    aad(job,"key")
    key=AESGCM.generate_key(bit_length=256)
    public=serialization.load_pem_public_key(public_pem)
    sealed=public.encrypt(key,padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),algorithm=hashes.SHA256(),label=aad(job,"key")))
    nonce=secrets.token_bytes(12)
    body=AESGCM(key).encrypt(nonce,json.dumps(request,ensure_ascii=False).encode(),aad(job,"request"))
    return {"version":1,"job":job,"key":b64(sealed),"nonce":b64(nonce),"ciphertext":b64(body)},key

def open_request(envelope,private_pem):
    from .v11_voice_recovery import validate_request
    hashes,serialization,_,padding,AESGCM=crypto()
    if envelope.get("version")!=1: raise ValueError("unsupported transport version")
    job=envelope["job"]; private=serialization.load_pem_private_key(private_pem,password=None)
    key=private.decrypt(unb64(envelope["key"]),padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),algorithm=hashes.SHA256(),label=aad(job,"key")))
    data=AESGCM(key).decrypt(unb64(envelope["nonce"]),unb64(envelope["ciphertext"]),aad(job,"request"))
    request=json.loads(data); validate_request(request)
    return request,key

def seal_result(root,job,key):
    *_,AESGCM=crypto()
    root=Path(root); buf=io.BytesIO()
    with zipfile.ZipFile(buf,"w",zipfile.ZIP_DEFLATED) as z:
        for p in sorted(root.iterdir()):
            if p.name=="manifest.json" or re.fullmatch(r"[A-Za-z0-9_-]{1,64}\.wav",p.name):
                if p.is_file(): z.write(p,p.name)
    nonce=secrets.token_bytes(12)
    return {"version":1,"job":job,"nonce":b64(nonce),
            "ciphertext":b64(AESGCM(key).encrypt(nonce,buf.getvalue(),aad(job,"result")))}

def restore_result(envelope,job,key,root):
    *_,AESGCM=crypto()
    if envelope.get("job")!=job or envelope.get("version")!=1: raise ValueError("wrong encrypted result")
    data=AESGCM(key).decrypt(unb64(envelope["nonce"]),unb64(envelope["ciphertext"]),aad(job,"result"))
    root=Path(root);root.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names=z.namelist()
        if len(names)!=len(set(names)) or "manifest.json" not in names or any(
            n!="manifest.json" and not re.fullmatch(r"[A-Za-z0-9_-]{1,64}\.wav",n) for n in names):
            raise ValueError("invalid result archive")
        if sum(x.file_size for x in z.infolist())>400*1024*1024: raise ValueError("result too large")
        for n in names:
            tmp=root/(n+".restore"); tmp.write_bytes(z.read(n));tmp.replace(root/n)

def main(argv=None):
    p=argparse.ArgumentParser();sub=p.add_subparsers(dest="cmd",required=True)
    q=sub.add_parser("keygen");q.add_argument("private");q.add_argument("public")
    q=sub.add_parser("seal");q.add_argument("request");q.add_argument("public");q.add_argument("envelope");q.add_argument("local_key")
    q=sub.add_parser("restore");q.add_argument("envelope");q.add_argument("local_key");q.add_argument("job");q.add_argument("output")
    q=sub.add_parser("runner");q.add_argument("envelope");q.add_argument("output");q.add_argument("--checkpoint");q.add_argument("--resume")
    a=p.parse_args(argv)
    if a.cmd=="keygen": keygen(a.private,a.public);return 0
    if a.cmd=="seal":
        env,key=seal_request(json.loads(Path(a.request).read_text()),Path(a.public).read_bytes())
        write_private(a.local_key,key);Path(a.envelope).write_text(json.dumps(env));print(env["job"]);return 0
    if a.cmd=="restore":
        restore_result(json.loads(Path(a.envelope).read_text()),a.job,Path(a.local_key).read_bytes(),a.output);return 0
    from importlib.metadata import version
    if version("google-genai")!="2.25.0": raise RuntimeError("GEMINI_SDK_VERSION_MISMATCH")
    from .v11_voice_recovery import run_recovery,validate_request
    import sys
    envelope=json.loads(Path(a.envelope).read_text())
    req,key=open_request(envelope,os.environ["TIC_V11_TRANSPORT_PRIVATE_KEY"].encode())
    root=Path(a.output); root.mkdir(parents=True,exist_ok=True)
    if a.resume and Path(a.resume).is_file():
        restore_result(json.loads(Path(a.resume).read_text()),envelope["job"],key,root)
    provider=[sys.executable,str(Path(__file__).resolve().parents[1]/"examples"/"gemini_voice_command.py")]
    status="BLOCKED"
    try:
        # Resume only missing lines across bounded passes, with persisted encrypted checkpoints.
        for _ in range(3):
            state=run_recovery(req,root,provider,timeout=75,max_seconds=420)
            status=state["status"]
            if a.checkpoint:
                checkpoint=Path(a.checkpoint);checkpoint.parent.mkdir(parents=True,exist_ok=True)
                tmp=checkpoint.with_suffix(".tmp");tmp.write_text(json.dumps(seal_result(root,envelope["job"],key)));tmp.replace(checkpoint)
            if status=="COMPLETE" or "CREDENTIAL_OR_SPENDING_CAP" in state["failed"].values(): break
    finally:
        if a.checkpoint and (root/"manifest.json").is_file():
            checkpoint=Path(a.checkpoint);checkpoint.parent.mkdir(parents=True,exist_ok=True)
            tmp=checkpoint.with_suffix(".tmp");tmp.write_text(json.dumps(seal_result(root,envelope["job"],key)));tmp.replace(checkpoint)
    print(json.dumps({"status":status}))
    return 0 if status=="COMPLETE" else 2

if __name__=="__main__": raise SystemExit(main())
