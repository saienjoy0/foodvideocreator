"""Strict v11 admission and final-inspection boundary (opt-in during migration)."""
from __future__ import annotations
import json
import os
from pathlib import Path
from .preprocess_gate import sha, semantic_errors, probe, call

def enabled():
    return os.getenv("FVC_REQUIRE_PREPROCESS") == "1"

def require_master(path, metadata):
    """Do not trust the imported metadata alone; verify persisted evidence and bytes."""
    if not enabled():
        return None
    try:
        metadata = metadata or {}
        p = Path(path).resolve()
        digest = sha(p)
        if metadata.get("preprocess_status") != "PASS" or metadata.get("preprocess_sha256") != digest:
            raise ValueError("missing or stale admission metadata")
        state = json.loads(Path(metadata["preprocess_state"]).read_text(encoding="utf-8"))
        if state.get("status") != "PASS" or state.get("master_sha256") != digest or Path(state["master"]).resolve() != p:
            raise ValueError("wrong master or state")
        if not state.get("sources") or any(sha(s["path"]) != s["sha256"] for s in state["sources"]):
            raise ValueError("original changed")
        entry = state["attempts"][-1]
        if entry.get("status") != "PASS" or entry.get("errors") != [] or entry.get("sha256") != digest or Path(entry["candidate"]).resolve() != p:
            raise ValueError("no matching inspection evidence")
        info = probe(p)
        if semantic_errors(entry["inspection"], digest, info["frames"]):
            raise ValueError("semantic evidence incomplete")
        return state
    except (OSError, ValueError, KeyError, TypeError, IndexError, RuntimeError) as exc:
        raise RuntimeError("PREPROCESS_ADMISSION_BLOCKED: " + str(exc)) from exc

FINAL_CHECKS = ("body_preserved", "approved_subtitle_only", "thumbnail_identity",
                "thumbnail_at_start", "original_overlay_absent", "repair_artifacts",
                "safety_notice", "framing", "audio_sync", "timeline", "full_decode")

def require_final(path, master_state, *, approved_video_sha, approved_thumbnail_sha, approved_video_path=None, approved_thumbnail_path=None, approved_text=None):
    if not enabled():
        return None
    cmd = os.getenv("FVC_FINAL_INSPECT")
    spool=os.getenv("FVC_GEMINI_REMOTE_SPOOL","").strip()
    local_first=os.getenv("FVC_CHAT_LOCAL_FIRST")=="1"
    if (not spool or local_first) and (not cmd or cmd == os.getenv("FVC_PREPROCESS_RENDER")):
        raise RuntimeError("FINAL_INDEPENDENT_INSPECTOR_REQUIRED")
    p = Path(path).resolve()
    digest = sha(p)
    info = probe(p)
    payload={"phase":"final", "video":str(p), "sha256":digest, "media":info,
             "master_sha256":master_state["master_sha256"],
             "approved_video_sha256":approved_video_sha,
             "approved_thumbnail_sha256":approved_thumbnail_sha,
             "analysis":master_state["analysis"],"approved_video_path":str(approved_video_path) if approved_video_path else None,
             "approved_thumbnail_path":str(approved_thumbnail_path) if approved_thumbnail_path else None,
             "approved_text":approved_text}
    if spool and not local_first:
        from .v11_remote_gemini import canonical
        import hashlib
        from .v11_voice_transport import write_private
        identity=hashlib.sha256(canonical(payload)).hexdigest()
        folder=Path(spool).resolve()/("final_"+identity)
        folder.mkdir(parents=True,exist_ok=True,mode=0o700)
        request=folder/"payload.json"
        if request.exists():
            if request.read_bytes()!=canonical(payload):raise RuntimeError("REMOTE_FINAL_REQUEST_CHANGED")
        else:write_private(request,canonical(payload))
        session=folder/"session";encrypted=session/"download_result/result.enc"
        if encrypted.is_file():
            from .v11_media_client import restore
            restored=restore(encrypted,session)
        elif os.getenv("FVC_GEMINI_REMOTE_GH")=="1":
            from .v11_actions_media_bridge import run
            restored=run(session,final_files=[p,approved_video_path,approved_thumbnail_path,request],authorized=True)
        else:raise RuntimeError("V11_REMOTE_FINAL_QA_PENDING:"+identity)
        if restored["status"]!="PASS":raise RuntimeError("FINAL_INDEPENDENT_INSPECTION_FAILED")
        report=json.loads(Path(restored["report_path"]).read_text())
    else:
        report = call(cmd,payload,1800)
    expected = {"sha256":digest, "master_sha256":master_state["master_sha256"],
                "approved_video_sha256":approved_video_sha, "approved_thumbnail_sha256":approved_thumbnail_sha}
    if any(report.get(k) != v for k,v in expected.items()) or sha(p) != digest:
        raise RuntimeError("FINAL_INSPECTION_IDENTITY_MISMATCH")
    for detector in ("ocr","logo","visual"):
        ids = (report.get("coverage") or {}).get(detector)
        if not isinstance(ids,list) or len(ids)!=info["frames"] or any(type(i) is not int for i in ids) or sorted(ids)!=list(range(info["frames"])):
            raise RuntimeError("FINAL_INSPECTION_COVERAGE_MISSING:"+detector)
    if not 0 < info["duration"] <= 180 or any((report.get("checks") or {}).get(k)!="PASS" for k in FINAL_CHECKS) or report.get("findings") != []:
        raise RuntimeError("FINAL_INDEPENDENT_INSPECTION_FAILED")
    return report
