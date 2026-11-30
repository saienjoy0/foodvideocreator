"""Conservative pre-approval pacing estimates. No audio acceleration.

These character-based estimates are only a preflight; actual WAV durations
and independent spoken-content/pace inspection are still required.
"""
from __future__ import annotations
import math
import unicodedata

MAX_ESTIMATED_MORA_PER_SEC=6.0
OCCUPANCY=.85

def estimated_mora(text):
    n=0.0
    for c in str(text):
        cat=unicodedata.category(c)
        if c.isspace() or cat.startswith(("P","Z")):
            continue
        if c in "ゃゅょャュョァィゥェォぁぃぅぇぉ":
            n+=.25
        elif "\u3400"<=c<="\u9fff":
            n+=2.0
        elif c.isascii() and c.isalnum():
            n+=2.0
        else:
            n+=1.0
    return n

def speech_budget(text,seconds):
    from .editorial import effective_char_count
    duration=estimated_mora(text)/MAX_ESTIMATED_MORA_PER_SEC
    available=max(0,float(seconds)*OCCUPANCY-.10)
    return {"effective_chars":effective_char_count(text),"estimated_mora":estimated_mora(text),
            "estimated_voice_seconds":duration,"available_voice_seconds":available,
            "result":"PASS" if duration<=available else "FAIL"}

def pacing_result(attention,segments,hook,full_text):
    from .editorial import compose_display_text, compose_spoken_text, effective_char_count
    ids=[str(s["segment_id"]) for s in attention]
    keys=[str(s.get("segment_id","")) for s in segments]
    errors=[]
    if not attention or len(set(keys))!=len(keys) or set(keys)!=set(ids):
        errors.append("SEGMENT_IDS")
    by_id={str(s.get("segment_id")):str(s.get("text") or "") for s in segments}
    hook=hook or {}
    hook_start=float(hook.get("visual_start_sec") or 0)
    hook_end=float(hook.get("visual_end_sec") or 0)
    spoken=str(hook.get("spoken_text") or "") if hook.get("audio_strategy")=="VOICE" else ""
    shown="" if hook.get("no_text") else str(hook.get("subtitle_text") or hook.get("spoken_text") or "")
    if shown!=spoken:
        errors.append("HOOK_TEXT_VOICE_MISMATCH")
    hb=speech_budget(spoken,max(0,hook_end-hook_start))
    if hb["result"]!="PASS": errors.append("HOOK_TOO_LONG")
    windows=[]
    for s in attention:
        sid=str(s["segment_id"]); a=float(s["start_sec"]); b=float(s["end_sec"])
        text=by_id.get(sid,"")
        if s["mode"]!="NARRATION_REQUIRED" and text:
            errors.append("SILENT_WINDOW:"+sid)
        overlap=max(0,min(b,hook_end)-max(a,hook_start)) if spoken else 0
        report=speech_budget(text,max(0,b-a-overlap))
        windows.append({"segment_id":sid,**report})
        if report["result"]!="PASS": errors.append("TOO_LONG:"+sid)
    if compose_display_text(attention,segments,hook)!=full_text or compose_spoken_text(attention,segments,hook)!=full_text:
        errors.append("EXACT_TEXT_MISMATCH")
    return {"result":"PASS" if not errors else "FAIL","density_qa":"ADAPTIVE_NO_MINIMUM",
            "effective_chars":effective_char_count(full_text),"density_min":None,
            "mode":"V11_NATURAL_PACING","hook":hb,"windows":windows,"errors":errors,
            "estimated_voice_seconds":hb["estimated_voice_seconds"]+sum(w["estimated_voice_seconds"] for w in windows)}
