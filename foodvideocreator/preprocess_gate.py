"""Fail-closed preprocessing coordinator. Production adapters must be configured."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
from pathlib import Path

CHECKS = (
    "chinese_text", "platform_logo", "account_id", "outro",
    "repair_artifacts", "content_preserved", "safety_notice",
    "timeline", "audio_sync", "transcript_complete", "framing",
)
DETECTORS = ("ocr", "logo", "visual")


def sha(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def write_json(path, data):
    path = Path(path)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


class AdapterBlocked(ValueError):
    pass


DEFERRED_CODES={"GEMINI_RATE_LIMIT_DEFERRED","GEMINI_SERVICE_DEFERRED","GEMINI_CALL_BUDGET_EXHAUSTED"}


def is_deferred(code):
    return code in DEFERRED_CODES or bool(re.fullmatch(r"V11_REMOTE_GEMINI_(?:PENDING|RETRY_DEFERRED):[a-f0-9]{64}",code))


def call(command, payload, timeout):
    try:
        result = subprocess.run(shlex.split(command), input=json.dumps(payload),
                                text=True, capture_output=True, check=True, timeout=timeout)
    except subprocess.CalledProcessError as exc:
        # Save only the adapter's bounded machine-readable error code; never
        # expose arbitrary stderr, source transcripts, paths or API credentials.
        matches=re.findall(r"V11_ADAPTER_BLOCKED:[A-Za-z]+Error:([A-Z][A-Z0-9_]*(?::[A-Za-z0-9_]+)*)",exc.stderr or "")
        if matches:
            raise AdapterBlocked(matches[-1][:160]) from None
        raise
    value = json.loads(result.stdout)
    if not isinstance(value, dict):
        raise ValueError("adapter must return a JSON object")
    return value


def probe(path):
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-count_frames", "-show_streams", "-show_format",
         "-of", "json", str(path)], capture_output=True, text=True, check=True)
    data = json.loads(result.stdout)
    v = next(s for s in data["streams"] if s["codec_type"] == "video")
    audios = [s for s in data["streams"] if s["codec_type"] == "audio"]
    return {"frames": int(v["nb_read_frames"]), "width": v["width"], "height": v["height"],
            "codec": v["codec_name"], "pixel_format": v["pix_fmt"],
            "duration": float(data["format"]["duration"]),
            "audio": len(audios), "audio_codecs": [a["codec_name"] for a in audios],
            "mp4": "mp4" in data["format"]["format_name"].split(",")}


def mechanical(path, audio_expected):
    info = probe(path)
    errors = []
    if (info["width"], info["height"]) != (1080, 1920):
        errors.append("resolution")
    if not (0 < info["duration"] <= 175.0):
        errors.append("duration")
    if info["frames"] <= 0 or not info["mp4"] or info["codec"] != "h264" or info["pixel_format"] != "yuv420p":
        errors.append("format")
    if info["audio"] != int(audio_expected) or any(a != "aac" for a in info["audio_codecs"]):
        errors.append("audio")
    result = subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-i", str(path),
                             "-f", "null", "-"], capture_output=True, text=True)
    if result.returncode or result.stderr.strip():
        errors.append("decode")
    return info, errors


def semantic_errors(report, digest, frames):
    errors = []
    if report.get("sha256") != digest:
        errors.append("wrong_file_sha")
    coverage = report.get("coverage") or {}
    for detector in DETECTORS:
        # Exact frame IDs, not an estimate derived from duration or FPS.
        ids = coverage.get(detector)
        if not isinstance(ids, list) or len(ids) != frames or any(type(x) is not int for x in ids) or sorted(ids) != list(range(frames)):
            errors.append("coverage:" + detector)
    checks = report.get("checks") or {}
    for key in CHECKS:
        if checks.get(key) != "PASS":
            errors.append("check:" + key)
    findings = report.get("findings")
    if not isinstance(findings, list) or findings:
        errors.append("unresolved_findings")
    return errors


def run_job(sources, job_dir, analyze_cmd, render_cmd, inspect_cmd, *, attempts=8, timeout=1800):
    if attempts < 1 or timeout <= 0:
        raise ValueError("positive attempt budget and timeout required")
    job = Path(job_dir).resolve()
    job.mkdir(parents=True, exist_ok=True)
    state_path = job / "state.json"
    sources = [Path(p).resolve() for p in sources]
    if not sources or any(not p.is_file() for p in sources):
        raise ValueError("source files required")
    manifest = [{"path": str(p), "sha256": sha(p)} for p in sources]
    state = {"status": "PENDING", "sources": manifest, "attempts": []}
    if state_path.exists():
        state = json.loads(state_path.read_text(encoding="utf-8"))
        if state["sources"] != manifest:
            raise ValueError("source changed; use a new job directory")
    def save(status, **kwargs):
        state.update(status=status, **kwargs)
        write_json(state_path, state)
        return state
    if not all((analyze_cmd, render_cmd, inspect_cmd)) or render_cmd == inspect_cmd:
        return save("BLOCKED", reason="real analysis/render/independent inspection adapters required")
    # Never reuse a PASS without checking that the actual artifact has not changed.
    if state["status"] == "PASS":
        master = Path(state["master"])
        if master.is_file() and sha(master) == state["master_sha256"]:
            return state
        return save("BLOCKED", reason="approved master changed")
    try:
        analysis = state.get("analysis")
        if analysis is None:
            analysis = call(analyze_cmd, {"sources": manifest, "job_dir": str(job)}, timeout)
            if (analysis.get("source_sha256") != [s["sha256"] for s in manifest]
                or type(analysis.get("audio_expected")) is not bool
                or not isinstance(analysis.get("screen_text"), list)
                or not isinstance(analysis.get("speech"), list)
                or analysis.get("transcript_status") != "PASS"
                or not isinstance(analysis.get("timeline"), list)
                or not analysis["timeline"]):
                return save("BLOCKED", reason="source analysis/transcript/timeline incomplete")
            save("RUNNING", analysis=analysis)
        for _ in range(attempts):
            previous=state["attempts"][-1] if state["attempts"] else {}
            if "check:transcript_complete" in previous.get("errors",[]):
                # Re-rendering the same text evidence cannot repair a bad ASR.
                # Ask the actual analyzer to re-listen; reuse verified visual
                # plans, but never promote a transcript just to clear QA.
                refreshed=call(analyze_cmd,{"sources":manifest,"job_dir":str(job),"previous_analysis":analysis,
                      "repair_reason":"transcript_complete"},timeout)
                if (refreshed.get("source_sha256")!=[s["sha256"] for s in manifest]
                    or refreshed.get("transcript_status")!="PASS"
                    or type(refreshed.get("audio_expected")) is not bool
                    or not isinstance(refreshed.get("speech"),list)
                    or not isinstance(refreshed.get("screen_text"),list)
                    or not refreshed.get("timeline")):
                    return save("BLOCKED",reason="transcript reanalysis incomplete")
                state.setdefault("transcript_reanalysis",[]).append({"after_attempt":previous.get("number"),"previous_speech":analysis.get("speech",[]),"new_speech":refreshed["speech"]})
                analysis=refreshed
                save("RUNNING",analysis=analysis)
            number = len(state["attempts"]) + 1
            candidate = job / f"candidate_{number:04d}.mp4"
            # A rate limit during inspection is not evidence of bad video.
            # Resume the exact unchanged rendered candidate, never a partial one.
            resume=False
            if previous.get("status")=="DEFERRED" and previous.get("sha256") and previous.get("render") is not None:
                old=Path(previous["candidate"]).resolve()
                if old.is_relative_to(job) and old.is_file() and sha(old)==previous["sha256"]:
                    candidate=old;resume=True
            if candidate.exists() and not resume:
                candidate.unlink()
            entry = {"number": number, "candidate": str(candidate)}
            if resume:entry["reused_candidate_from"]=previous["number"]
            state["attempts"].append(entry)
            save("REPAIRING", reason=None)
            payload = {"sources": manifest, "analysis": analysis, "output": str(candidate),
                       "history": state["attempts"][:-1], "attempt": number}
            try:
                entry["render"] = previous["render"] if resume else call(render_cmd, payload, timeout)
                if not candidate.is_file():
                    raise ValueError("candidate missing")
                digest = sha(candidate)
                info, errors = mechanical(candidate, analysis["audio_expected"])
                entry.update(sha256=digest, media=info)
                report = call(inspect_cmd, {"video": str(candidate), "sha256": digest,
                              "media": info, "sources": manifest, "analysis": analysis}, timeout)
                entry["inspection"] = report
                errors += semantic_errors(report, digest, info["frames"])
                if sha(candidate) != digest or any(sha(p) != s["sha256"] for p, s in zip(sources, manifest)):
                    errors.append("input_or_output_changed")
                entry["errors"] = errors
                if not errors:
                    entry["status"] = "PASS"
                    return save("PASS", master=str(candidate), master_sha256=digest, reason=None,resume_available=False)
            except (OSError, ValueError, KeyError, StopIteration, subprocess.SubprocessError) as exc:
                entry["errors"] = [str(exc) if isinstance(exc,AdapterBlocked) else type(exc).__name__]
                if isinstance(exc,AdapterBlocked) and is_deferred(str(exc)):
                    entry["status"]="DEFERRED"
                    return save("BLOCKED",reason=str(exc),resume_available=True)
            entry["status"] = "FAIL"
            save("FAIL")
        return save("BLOCKED", reason="attempt budget exhausted; resume with same job directory")
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        return save("BLOCKED", reason=str(exc) if isinstance(exc,AdapterBlocked) else type(exc).__name__,resume_available=isinstance(exc,AdapterBlocked) and is_deferred(str(exc)))


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--job-dir", required=True)
    p.add_argument("--attempts", type=int, default=8, help="per invocation; resume same directory")
    p.add_argument("--timeout", type=int, default=1800)
    p.add_argument("sources", nargs="+")
    a = p.parse_args(argv)
    result = run_job(a.sources, a.job_dir, os.getenv("FVC_PREPROCESS_ANALYZE"),
                     os.getenv("FVC_PREPROCESS_RENDER"), os.getenv("FVC_PREPROCESS_INSPECT"),
                     attempts=a.attempts, timeout=a.timeout)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["status"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
