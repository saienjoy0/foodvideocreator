#!/usr/bin/env python3
"""Synthesize one missing, previously approved TIC flower narration segment."""
import json, os, subprocess, sys, wave
from pathlib import Path
sid=sys.argv[1]
if sid not in [f"s{i:02}" for i in range(2,9)]:
    raise SystemExit("invalid segment")
r=json.loads(Path("voice_batches/tic_mohr_flower_20261122_8lines.json").read_text(encoding="utf-8"))
item=next(x for x in r["lines"] if x["id"]==sid)
output=Path("tts_flower_missing")/f"{sid}.wav"
output.parent.mkdir(parents=True,exist_ok=True)
profile=dict(r["profile"])
profile["model"]="gemini-3.8-flash-lite-tts"
req={"text":item["text"],"profile":profile,"output_path":str(output.resolve())}
key=os.getenv("GEMINI_API_KEY","")
if not key: raise SystemExit("GEMINI_API_KEY missing")
for n in range(1,4):
    print(f"Attempt {n}/3 for {sid}",flush=True)
    try:
        p=subprocess.run([sys.executable,"examples/gemini_voice_command.py"],input=json.dumps(req,ensure_ascii=False),text=True,capture_output=True,timeout=145)
    except subprocess.TimeoutExpired:
        print(f"{sid}: timeout",flush=True)
        if n==3: raise SystemExit(2)
        continue
    if p.returncode==0:
        with wave.open(str(output),"rb") as f:
            rate=f.getframerate(); duration=f.getnframes()/rate
            assert rate>0 and f.getnframes()>0
        Path("tts_flower_missing").joinpath(f"{sid}.json").write_text(json.dumps({"id":sid,"text":item["text"],"wav":output.name,"duration":duration},ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
        print(f"SUCCESS {sid} {duration:.2f}s",flush=True)
        raise SystemExit(0)
    err=(p.stderr or "")[-2500:]
    print(f"{sid}: {err}",flush=True)
    if "API_KEY_INVALID" in err or "monthly spending cap" in err:
        raise SystemExit(f"blocked: {err[-450:]}")
    if n==3: raise SystemExit("generation failed")
raise SystemExit("generation failed")
