"""Place verified per-line WAVs in editorial windows without speed changes."""
from __future__ import annotations
import json
import math
import re
import wave
from pathlib import Path
from .v11_voice_recovery import wav_info
from .v11_pacing import speech_budget

def make_voice_plan(script,analysis):
    hook=script.get("selected_hook") or {}
    blocks=[]
    if hook.get("audio_strategy")=="VOICE" and hook.get("spoken_text"):
        blocks.append({"start":float(hook["visual_start_sec"]),"end":float(hook["visual_end_sec"]),"text":hook["spoken_text"]})
    by_id={str(x["segment_id"]):x.get("text","") for x in script.get("segment_texts",[])}
    for seg in sorted(analysis["attention_segments"],key=lambda x:float(x["start_sec"])):
        text=by_id.get(str(seg["segment_id"]),"")
        if not text:continue
        if seg["mode"]!="NARRATION_REQUIRED":raise RuntimeError("V11_SILENT_WINDOW_HAS_VOICE")
        a,b=float(seg["start_sec"]),float(seg["end_sec"])
        if blocks and blocks[0]["start"]<b and blocks[0]["end"]>a:
            a=max(a,blocks[0]["end"])
        blocks.append({"start":a,"end":b,"text":text})
    if "".join(b["text"] for b in blocks)!=script["spoken_text"] or script["spoken_text"]!=script["display_text"]:
        raise RuntimeError("V11_VOICE_SCRIPT_MISMATCH")
    result=[]; last=0.0
    for block in blocks:
        if not 0<=block["start"]<block["end"] or block["start"]<last-1e-6:
            raise RuntimeError("V11_VOICE_WINDOW_OVERLAP")
        if speech_budget(block["text"],block["end"]-block["start"])["result"]!="PASS":
            raise RuntimeError("V11_SCRIPT_SHORTEN_REAPPROVAL_REQUIRED")
        last=block["end"]
        # Split only at sentence punctuation. No character is discarded.
        parts=re.findall(r"[^。！？!?]*[。！？!?]+|[^。！？!?]+$",block["text"])
        if "".join(parts)!=block["text"] or any(t!=t.strip() for t in parts):
            raise RuntimeError("V11_VOICE_LINE_BOUNDARY_INVALID")
        result.append({**block,"lines":[{"id":f"a{sum(len(x['lines']) for x in result)+i+1:04d}","text":t}
                                             for i,t in enumerate(parts)]})
    if not result:raise RuntimeError("V11_EMPTY_NARRATION")
    return result

def render_voice_schedule(blocks,voice_dir,output,verify_line,duration):
    """Independent listening gives actual voiced intervals; PCM is never resampled."""
    rate=24000; total=math.floor(duration*rate); pcm=bytearray(total*2); cues=[]; reports=[]
    for block in blocks:
        cursor=round(block["start"]*rate)
        limit=min(total,math.floor(block["end"]*rate))
        for line in block["lines"]:
            path=Path(voice_dir)/(line["id"]+".wav")
            info=wav_info(path)
            if not info:raise RuntimeError("V11_MISSING_OR_INVALID_WAV")
            checked=verify_line(path,line["text"],info["seconds"])
            if checked.get("matched") is not True or checked.get("natural_speed") is not True:
                raise RuntimeError("V11_VOICE_SPOKEN_CONTENT_OR_SPEED_FAIL")
            a,b=float(checked["start"]),float(checked["end"])
            if not 0<=a<b<=info["seconds"]+.001:
                raise RuntimeError("V11_VOICE_ALIGNMENT_FAIL")
            if cursor+info["frames"]>limit:
                raise RuntimeError("V11_SCRIPT_SHORTEN_REAPPROVAL_REQUIRED")
            with wave.open(str(path),"rb") as f:
                data=f.readframes(f.getnframes())
            pcm[cursor*2:(cursor+info["frames"])*2]=data
            start=cursor/rate+a; end=cursor/rate+b
            cues.append({"text":line["text"],"speech_start":start,"speech_end":end,
                         "start":max(0,start-.15),"end":end})
            reports.append({"id":line["id"],"text":line["text"],"wav_sha256":info["sha256"],
                            "speech_start":start,"speech_end":end,"natural_speed":True})
            cursor+=info["frames"]+round(.18*rate)
    for i in range(1,len(cues)):
        if cues[i]["start"]<cues[i-1]["end"]:
            cues[i]["start"]=cues[i-1]["end"]
        if cues[i]["start"]>=cues[i]["end"]:
            raise RuntimeError("V11_SUBTITLE_ALIGNMENT_OVERLAP")
    with wave.open(str(output),"wb") as f:
        f.setnchannels(1);f.setsampwidth(2);f.setframerate(rate);f.writeframes(pcm)
    return {"cues":cues,"lines":reports,"duration":total/rate,"speed_factor":1.0}
