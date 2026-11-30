"""Conservative pre-approval pacing estimates. No audio acceleration.

These character-based estimates are only a preflight; actual WAV durations
and independent spoken-content/pace inspection are still required.
"""
from __future__ import annotations
import math
import re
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

def repeated_sentences(text):
    """Detect exact repeated complete sentences; semantic repetition is reviewed separately."""
    seen=set(); repeated=[]
    for sentence in re.split(r"[。！？!?\n]+",str(text)):
        normalized="".join(c for c in unicodedata.normalize("NFKC",sentence)
                           if not c.isspace() and not unicodedata.category(c).startswith("P"))
        if len(normalized)<6: continue
        if normalized in seen and normalized not in repeated: repeated.append(normalized)
        seen.add(normalized)
    return repeated

def pacing_result(attention,segments,hook,full_text):
    from .editorial import compose_display_text, compose_spoken_text, effective_char_count
    ids=[str(s["segment_id"]) for s in attention]
    keys=[str(s.get("segment_id","")) for s in segments]
    errors=[]
    if not attention or len(set(ids))!=len(ids) or len(set(keys))!=len(keys) or set(keys)!=set(ids):
        errors.append("SEGMENT_IDS")
    by_id={str(s.get("segment_id")):str(s.get("text") or "") for s in segments}
    hook=hook or {}
    hook_start=float(hook.get("visual_start_sec") or 0)
    hook_end=float(hook.get("visual_end_sec") or 0)
    spoken=str(hook.get("spoken_text") or "") if hook.get("audio_strategy")=="VOICE" else ""
    shown="" if hook.get("no_text") else str(hook.get("subtitle_text") or hook.get("spoken_text") or "")
    if not math.isfinite(hook_start) or not math.isfinite(hook_end) or hook_start<0 or hook_end<hook_start:
        errors.append("INVALID_HOOK_WINDOW")
    if spoken and (hook_end<=hook_start or hook_end>min(3.0,max((float(s["end_sec"]) for s in attention),default=0))):
        errors.append("INVALID_HOOK_WINDOW")
    if shown!=spoken:
        errors.append("HOOK_TEXT_VOICE_MISMATCH")
    hb=speech_budget(spoken,max(0,hook_end-hook_start))
    if hb["result"]!="PASS": errors.append("HOOK_TOO_LONG")
    windows=[]
    for s in attention:
        sid=str(s["segment_id"]); a=float(s["start_sec"]); b=float(s["end_sec"])
        text=by_id.get(sid,"")
        if not math.isfinite(a) or not math.isfinite(b) or b<=a or a<0:
            errors.append("INVALID_SEGMENT_WINDOW:"+sid)
        if spoken and s["mode"]!="NARRATION_REQUIRED" and min(b,hook_end)>max(a,hook_start):
            errors.append("HOOK_SILENT_WINDOW:"+sid)
        if s["mode"]!="NARRATION_REQUIRED" and text:
            errors.append("SILENT_WINDOW:"+sid)
        overlap=max(0,min(b,hook_end)-max(a,hook_start)) if spoken else 0
        report=speech_budget(text,max(0,b-a-overlap))
        windows.append({"segment_id":sid,**report})
        if report["result"]!="PASS": errors.append("TOO_LONG:"+sid)
    if repeated_sentences(full_text): errors.append("REPEATED_SENTENCE")
    if compose_display_text(attention,segments,hook)!=full_text or compose_spoken_text(attention,segments,hook)!=full_text:
        errors.append("EXACT_TEXT_MISMATCH")
    return {"result":"PASS" if not errors else "FAIL","density_qa":"ADAPTIVE_NO_MINIMUM",
            "effective_chars":effective_char_count(full_text),"density_min":None,
            "mode":"V11_NATURAL_PACING","hook":hb,"windows":windows,"errors":errors,
            "estimated_voice_seconds":hb["estimated_voice_seconds"]+sum(w["estimated_voice_seconds"] for w in windows)}
