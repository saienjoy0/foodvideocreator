"""Two-phase media session: bootstrap key, then process only a complete commit."""
import os,json,base64,re,sys,subprocess
from pathlib import Path
from .v11_voice_transport import crypto,aad,write_private
from .v11_media_transport import open_input,seal_output,digest
from .v11_ephemeral_voice import init,REPO
from .v11_media_worker import execute

def wrapping_key(job):
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    hashes,*_=crypto()
    secret=os.environ["GEMINI_API_KEY"].encode()
    if len(secret)<16:raise RuntimeError("MISSING_WRAP_SECRET")
    return HKDF(algorithm=hashes.SHA256(),length=32,salt=bytes.fromhex(job),info=b"tic-media-bootstrap-v2").derive(secret)

def bootstrap(job,root):
    root=Path(root);session=init(job,root)
    *_,AES=crypto()
    nonce=os.urandom(12)
    private=root/"private.pem"
    wrapped=nonce+AES(wrapping_key(job)).encrypt(nonce,private.read_bytes(),aad(job,"bootstrap-v2"))
    write_private(root/"private.enc",wrapped)
    private.unlink()

def process(job,root,checkout):
    root=Path(root);checkout=Path(checkout)
    prefix=checkout/"v11_media_requests"/job
    header=json.loads((prefix/"header.json").read_text())
    marker=json.loads((checkout/"v11_media_ready"/(job+".json")).read_text())
    if marker!={"version":2,"job":job,"bootstrap_run":str(header["run_id"]),"bootstrap_sha":header["head_sha"]}:raise RuntimeError("READY_IDENTITY")
    run=json.loads(subprocess.check_output(["gh","api",f"repos/{REPO}/actions/runs/{header['run_id']}"]))
    if run["head_sha"]!=header["head_sha"] or run["name"]!="TIC v11 media bootstrap" or run["conclusion"]!="success":raise RuntimeError("BOOTSTRAP_IDENTITY")
    root.mkdir(parents=True,exist_ok=False,mode=0o700)
    subprocess.run(["gh","run","download",str(header["run_id"]),"--repo",REPO,"--name","tic-media-bootstrap-"+job,"--dir",str(root)],check=True,capture_output=True)
    session=json.loads((root/"session.json").read_text())
    from .v11_media_transport import verify_session
    public=verify_session(session,job,header["run_id"],header["head_sha"])
    *_,AES=crypto()
    wrapped=(root/"private.enc").read_bytes()
    private=AES(wrapping_key(job)).decrypt(wrapped[:12],wrapped[12:],aad(job,"bootstrap-v2"))
    _,serialization,*_=crypto()
    actual=serialization.load_pem_private_key(private,password=None).public_key().public_bytes(serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo)
    if actual!=public:raise RuntimeError("BOOTSTRAP_KEY_MISMATCH")
    chunks=[base64.b64decode((prefix/f"part_{i:04d}.b64").read_bytes(),validate=True) for i in range(len(header["chunks"]))]
    raw,key=open_input(header,chunks,private,job,header["run_id"],header["head_sha"])
    status,data=execute(root,raw)
    (root/"result.enc").write_bytes(seal_output(data,job,key))
    print(json.dumps({"status":status}))
    return 0 if status=="PASS" else 2

if __name__=="__main__":
    mode,job,root,*rest=sys.argv[1:]
    aad(job,"bootstrap-v2")
    if mode=="init":bootstrap(job,root)
    elif mode=="process":raise SystemExit(process(job,root,rest[0]))
    else:raise ValueError("mode")
