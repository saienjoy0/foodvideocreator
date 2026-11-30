"""Private client helpers for connector-driven ephemeral GitHub voice sessions.

The connector creates the marker, resolves its exact workflow run, and retrieves
the public-key artifact from that run. The local client performs encryption,
keeps its AES key private and validates every recovered WAV before use.
"""
import argparse
import hashlib
import json
from pathlib import Path
from .v11_voice_transport import aad,seal_request,restore_result,write_private
from .v11_voice_recovery import validate_request,wav_info

def prepare(request,session,*,job,run_id,head_sha,root):
    identity=validate_request(request)
    aad(job,"session")
    if session.get("version")!=1 or session.get("job")!=job or str(session.get("run_id"))!=str(run_id) or session.get("head_sha")!=head_sha:
        raise RuntimeError("EPHEMERAL_PUBLIC_KEY_IDENTITY_MISMATCH")
    public=session["public_pem"].encode()
    if hashlib.sha256(public).hexdigest()!=session["public_sha256"]:
        raise RuntimeError("EPHEMERAL_PUBLIC_KEY_HASH_MISMATCH")
    root=Path(root);root.mkdir(parents=True,exist_ok=True,mode=0o700)
    state=root/"session_state.json";key_path=root/"request.key";envelope=root/"request.enc.json"
    if any(p.exists() for p in (state,key_path,envelope)):
        raise RuntimeError("EPHEMERAL_SESSION_ALREADY_PREPARED")
    sealed,key=seal_request(request,public,job=job)
    write_private(key_path,key)
    write_private(state,json.dumps({"job":job,"run_id":str(run_id),"head_sha":head_sha,"identity":identity}).encode())
    write_private(envelope,json.dumps(sealed).encode())
    write_private(root/"locked_request.json",json.dumps(request,ensure_ascii=False).encode())
    return envelope

def recover(request,result,root):
    root=Path(root);state=json.loads((root/"session_state.json").read_text())
    if validate_request(request)!=state["identity"]:
        raise RuntimeError("LOCKED_VOICE_REQUEST_CHANGED")
    dest=root/"wav"
    restore_result(result,state["job"],(root/"request.key").read_bytes(),dest)
    manifest=json.loads((dest/"manifest.json").read_text())
    if manifest.get("request_sha256")!=state["identity"]:
        raise RuntimeError("VOICE_RESULT_REQUEST_MISMATCH")
    good=[]
    for line in request["lines"]:
        entry=manifest.get("success",{}).get(line["id"])
        if entry is None:continue
        info=wav_info(dest/(line["id"]+".wav"))
        if not info or entry.get("sha256")!=info["sha256"] or entry.get("text_sha256")!=hashlib.sha256(line["text"].encode()).hexdigest():
            raise RuntimeError("VOICE_RESULT_WAV_INTEGRITY")
        good.append(line["id"])
    missing=[line["id"] for line in request["lines"] if line["id"] not in good]
    if manifest.get("status")=="COMPLETE" and missing:
        raise RuntimeError("VOICE_MANIFEST_FALSE_COMPLETE")
    return {"status":"COMPLETE" if not missing and manifest.get("status")=="COMPLETE" else "BLOCKED","success":good,"missing":missing,"wav_dir":str(dest)}

def collect(request,session_roots,root):
    """Keep valid WAVs from completed/partial sessions; request only missing lines.

    Each session must contain its own exact locked subset and previously
    authenticated recovered manifest. No successful line is overwritten.
    """
    import shutil
    root=Path(root);root.mkdir(parents=True,exist_ok=True,mode=0o700)
    identity=validate_request(request)
    manifest_path=root/"manifest.json"
    if manifest_path.is_file():
        manifest=json.loads(manifest_path.read_text())
        if manifest.get("request_sha256")!=identity:raise RuntimeError("LOCKED_VOICE_REQUEST_CHANGED")
    else:manifest={"request_sha256":identity,"success":{},"status":"BLOCKED","missing":[]}
    original={line["id"]:line for line in request["lines"]}
    for lid,entry in list(manifest["success"].items()):
        info=wav_info(root/(lid+".wav"))
        if lid not in original or not info or entry.get("sha256")!=info["sha256"] or entry.get("text_sha256")!=hashlib.sha256(original[lid]["text"].encode()).hexdigest():
            raise RuntimeError("PERSISTED_VOICE_INTEGRITY_FAIL")
    for session in session_roots:
        s=Path(session)
        subset=json.loads((s/"locked_request.json").read_text())
        if subset["profile"]!=request["profile"] or any(original.get(x["id"])!=x for x in subset["lines"]):
            raise RuntimeError("SESSION_VOICE_PROFILE_OR_TEXT_CHANGED")
        state=json.loads((s/"session_state.json").read_text())
        identity_subset=validate_request(subset)
        m=json.loads((s/"wav/manifest.json").read_text())
        if state["identity"]!=identity_subset or m["request_sha256"]!=identity_subset:
            raise RuntimeError("SESSION_VOICE_MANIFEST_MISMATCH")
        for line in subset["lines"]:
            lid=line["id"];entry=m.get("success",{}).get(lid)
            if not entry:continue
            p=s/"wav"/(lid+".wav");info=wav_info(p)
            if not info or entry.get("sha256")!=info["sha256"] or entry.get("text_sha256")!=hashlib.sha256(line["text"].encode()).hexdigest():
                raise RuntimeError("SESSION_WAV_INTEGRITY_FAIL")
            if lid in manifest["success"]:continue
            target=root/(lid+".wav")
            if target.exists():raise RuntimeError("UNREGISTERED_WAV_ALREADY_EXISTS")
            shutil.copyfile(p,target)
            manifest["success"][lid]=entry
    missing=[x for x in request["lines"] if x["id"] not in manifest["success"]]
    manifest["missing"]=[x["id"] for x in missing]
    manifest["status"]="COMPLETE" if not missing else "BLOCKED"
    tmp=manifest_path.with_suffix(".tmp");tmp.write_text(json.dumps(manifest,ensure_ascii=False));tmp.replace(manifest_path)
    return {"status":manifest["status"],"wav_dir":str(root),"missing_request":{"profile":request["profile"],"lines":missing}}

def main():
    p=argparse.ArgumentParser();s=p.add_subparsers(dest="mode",required=True)
    a=s.add_parser("prepare");a.add_argument("request");a.add_argument("session");a.add_argument("root");a.add_argument("job");a.add_argument("run_id");a.add_argument("head_sha")
    a=s.add_parser("recover");a.add_argument("request");a.add_argument("result");a.add_argument("root")
    a=s.add_parser("collect");a.add_argument("request");a.add_argument("root");a.add_argument("sessions",nargs="*")
    a=p.parse_args();req=json.loads(Path(a.request).read_text())
    if a.mode=="prepare":
        path=prepare(req,json.loads(Path(a.session).read_text()),job=a.job,run_id=a.run_id,head_sha=a.head_sha,root=a.root)
        print(str(path));return 0
    if a.mode=="collect":
        r=collect(req,a.sessions,a.root)
        print(json.dumps({"status":r["status"],"missing_count":len(r["missing_request"]["lines"]),"wav_dir":r["wav_dir"]}));return 0
    r=recover(req,json.loads(Path(a.result).read_text()),a.root)
    print(json.dumps(r));return 0 if r["status"]=="COMPLETE" else 2

if __name__=="__main__":raise SystemExit(main())
