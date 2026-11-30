"""Upload-first runner. Only the small wrapped AES key is awaited."""
import base64,json,os,sys,time
from pathlib import Path
from .v11_media_upload_first import validate,verify_chunks,open_payload,header_bytes,digest
from .v11_ephemeral_voice import init
from .v11_media_worker import execute,read_remote
from .v11_media_transport import seal_output,unpack,pack,INPUT_MAX,OUTPUT_MAX
from .v11_gemini_resilience import atomic

def load(job,checkout,marker_path):
    checkout=Path(checkout)
    prefix=checkout/"v11_media_v3"/job
    h=json.loads((prefix/"header.json").read_text())
    rows=validate(h,job)
    marker=json.loads(Path(marker_path).read_text())
    if marker!={"version":3,"job":job,"header_sha256":digest(header_bytes(h))}:raise RuntimeError("V3_READY_IDENTITY")
    chunks=[base64.b64decode((prefix/f"part_{i:04d}.b64").read_bytes(),validate=True) for i in range(len(rows))]
    verify_chunks(h,chunks,job)
    return h,chunks

def run(job,root,checkout,marker_path,wait=600):
    root=Path(root)
    h,chunks=load(job,checkout,marker_path)
    session=json.loads((root/"session.json").read_text())
    rid=os.environ["GITHUB_RUN_ID"];head=os.environ["GITHUB_SHA"];attempt=int(os.environ["GITHUB_RUN_ATTEMPT"])
    deadline=time.monotonic()+wait
    path=f"v11_media_v3_keys/{job}/{rid}-{attempt}.json"
    while time.monotonic()<deadline:
        envelope=read_remote(path)
        if envelope is not None:break
        time.sleep(5)
    else:raise RuntimeError("V3_KEY_WAIT_EXPIRED")
    raw,key=open_payload(h,chunks,json.loads(envelope),session,(root/"private.pem").read_bytes(),job,rid,head,attempt)
    (root/"private.pem").unlink()
    # Synthetic transport-only operation. Never treated as a production video.
    import io,zipfile
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        meta=json.loads(z.read("manifest.json"))["metadata"]
    if meta.get("operation")=="transport_smoke":
        m=unpack(raw,root/"smoke",INPUT_MAX)
        if m["metadata"]!={"operation":"transport_smoke","authorized":True} or set(m["files"])!={"fixture.bin"}:raise RuntimeError("V3_SMOKE_MANIFEST")
        report=root/"transport.json"
        atomic(report,json.dumps({"status":"TRANSPORT_PASS","sha256":m["files"]["fixture.bin"]["sha256"],"size":m["files"]["fixture.bin"]["size"]}).encode())
        data=pack({"transport.json":report},{"operation":"transport_smoke","status":"TRANSPORT_PASS","input_files":m["files"]},OUTPUT_MAX)
        status="TRANSPORT_PASS"
    else:status,data=execute(root,raw)
    atomic(root/"result.enc",seal_output(data,job,key))
    print(json.dumps({"status":status}))
    return 0 if status in ("PASS","TRANSPORT_PASS") else 2

if __name__=="__main__":
    mode,job,root,checkout,marker=sys.argv[1:]
    try:
        if mode=="init":
            load(job,checkout,marker)
            init(job,root)
        elif mode=="run":raise SystemExit(run(job,root,checkout,marker))
        else:raise RuntimeError("V3_MODE")
    except Exception as exc:
        # Only a fixed error class; never print plaintext data or keys.
        # Expose only a fixed allowlist of non-sensitive protocol failures.
        # Other exceptions retain class-only logging.
        safe_codes={"V3_READY_IDENTITY","V3_KEY_WAIT_EXPIRED","V3_SMOKE_MANIFEST","V3_MODE"}
        reason=str(exc) if type(exc) is RuntimeError and str(exc) in safe_codes else type(exc).__name__
        print("V3_WORKER_BLOCKED:"+reason,file=sys.stderr)
        raise SystemExit(2)
