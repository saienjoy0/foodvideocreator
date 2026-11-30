"""Deterministic FFmpeg assembly for already cleaned full-length clips.
The cleaner must preserve source geometry and timing; it is not a mock.
"""
from __future__ import annotations
import json
import math
import os
import subprocess
import sys
from pathlib import Path

from .preprocess_gate import call, probe, sha


def make_timeline(clips, opening_product, ending_product):
    timeline = [(i,float(a),float(b)) for i,c in enumerate(clips) for a,b in c.get("intervals",[[c["start"],c["end"]]])]
    if any(not (math.isfinite(a) and math.isfinite(b) and 0 <= a < b) for _,a,b in timeline):
        raise ValueError("invalid trim")
    duration = sum(b-a for _,a,b in timeline)
    if duration >= 120 and not opening_product and ending_product:
        tail, head = [], []
        remain = 15.0
        for i,a,b in reversed(timeline):
            if remain <= 0:
                head.insert(0,(i,a,b))
            elif b-a <= remain:
                tail.insert(0,(i,a,b))
                remain -= b-a
            else:
                tail.insert(0,(i,b-remain,b))
                head.insert(0,(i,a,b-remain))
                remain = 0
        timeline = tail+head
    return timeline, max(1.0,duration/175.0)


def run_ffmpeg(args):
    subprocess.run(["ffmpeg","-v","error","-xerror","-y","-filter_complex_threads","1",
                    *args],check=True)


def atempo(speed):
    factors=[]
    while speed > 2:
        factors.append("atempo=2")
        speed/=2
    factors.append(f"atempo={speed:.12f}")
    return ",".join(factors)


def geometry(info, retain, crop_center=.5):
    w,h=info["width"],info["height"]
    if w*16==h*9:
        return "[0:v]scale=1080:1920,setsar=1[v0]"
    if not 0.7 <= retain <= 1.0:
        raise ValueError("invalid framing retention")
    cw=min(w,int(w*retain)//2*2)
    if cw<2:
        raise ValueError("invalid crop")
    if not math.isfinite(crop_center) or not 0<=crop_center<=1:
        raise ValueError("invalid crop center")
    x=max(0,min(w-cw,round(crop_center*w-cw/2)))
    return (f"[0:v]crop={cw}:ih:{x}:0:exact=1,split[front][bg];"
            "[bg]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=35:2[b];"
            "[front]scale=1080:1920:force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1[f];"
            "[b][f]overlay=(W-w)/2:(H-h)/2,setsar=1[v0]")


def render(payload):
    cleaner=os.getenv("FVC_PREPROCESS_CLEAN")
    if not cleaner:
        raise ValueError("real cleaner adapter is required")
    analysis=payload["analysis"]
    sources=payload["sources"]
    clips=analysis["clips"]
    if len(clips)!=len(sources) or type(analysis["opening_product"]) is not bool or type(analysis["ending_product"]) is not bool:
        raise ValueError("incomplete clip analysis")
    timeline,speed=make_timeline(clips,analysis["opening_product"],analysis["ending_product"])
    out=Path(payload["output"]).resolve()
    work=out.parent/(out.stem+"_work")
    work.mkdir(exist_ok=True)
    cleaned=call(cleaner,{**payload,"work_dir":str(work)},1800)
    paths=[Path(p).resolve() for p in cleaned["clips"]]
    if len(paths)!=len(sources) or cleaned.get("source_sha256")!=[s["sha256"] for s in sources]:
        raise ValueError("cleaner source mismatch")
    originals=[probe(s["path"]) for s in sources]
    for p,original in zip(paths,originals):
        x=probe(p)
        if (x["width"],x["height"],x["frames"])!=(original["width"],original["height"],original["frames"]) or abs(x["duration"]-original["duration"])>0.1:
            raise ValueError("cleaner changed geometry or timing")
    fps=float(analysis.get("fps",30))
    if not 1<=fps<=120:
        raise ValueError("invalid fps")
    # Round the speed up enough to leave one output frame for mux rounding.
    duration=sum(b-a for _,a,b in timeline)
    if duration>175:
        speed=max(speed,duration/(175-2/fps))
    audio=analysis["audio_expected"]
    parts=[]
    for j,(i,a,b) in enumerate(timeline):
        if b>originals[i]["duration"]+0.01:
            raise ValueError("trim past source")
        part=work/f"part_{j:04d}.mp4"
        args=["-ss",str(a),"-t",str(b-a),"-i",str(paths[i])]
        filters=geometry(originals[i],float(clips[i].get("retain_width",0.75)),float(clips[i].get("crop_center",.5)))
        filters+=f";[v0]setpts=(PTS-STARTPTS)/{speed:.12f},fps={fps},format=yuv420p[v]"
        if audio:
            if originals[i]["audio"] and clips[i].get("keep_audio",True):
                args+=["-ss",str(a),"-t",str(b-a),"-i",sources[i]["path"]]
                filters+=f";[1:a]asetpts=PTS-STARTPTS,{atempo(speed)},aresample=48000,aformat=channel_layouts=stereo,apad[a]"
            else:
                args+=["-f","lavfi","-i","anullsrc=r=48000:cl=stereo"]
                filters+=";[1:a]anull[a]"
        args+=["-filter_complex",filters,"-map","[v]"]
        args+=["-map","[a]","-c:a","aac","-b:a","192k"] if audio else ["-an"]
        args+=["-t",f"{(b-a)/speed:.9f}","-c:v","libx264","-crf","19","-preset","fast","-pix_fmt","yuv420p","-movflags","+faststart",str(part)]
        run_ffmpeg(args)
        parts.append(part)
    # Filenames are generated by this program; no user path is inserted in concat syntax.
    listing=work/"concat.txt"
    listing.write_text("".join(f"file '{p.name}'\n" for p in parts))
    run_ffmpeg(["-f","concat","-safe","1","-i",str(listing),"-c","copy","-movflags","+faststart",str(out)])
    mapped=[]; cursor=0.0
    for i,a,b in timeline:
        end=cursor+(b-a)/speed
        mapped.append({"source_index":i,"start":a,"end":b,"output_start":cursor,"output_end":end});cursor=end
    return {"timeline":mapped,"speed":speed,
            "output_sha256":sha(out)}


if __name__=="__main__":
    print(json.dumps(render(json.load(sys.stdin)),ensure_ascii=False))
