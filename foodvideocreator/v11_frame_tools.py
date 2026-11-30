"""Actual frame, OCR, logo and pixel repair primitives for authorized media.

No network calls and no user asset is committed. Production semantic
judgment is supplied separately; these primitives never return a job PASS.
"""
from __future__ import annotations
import csv
import io
import math
import os
import subprocess
import json
from pathlib import Path
from fractions import Fraction

def cv():
    import cv2
    return cv2

def frame_stream(path):
    """Decode in presentation order, compare actual count with ffprobe."""
    from .preprocess_gate import probe
    info=probe(path); cap=cv().VideoCapture(str(path))
    if not cap.isOpened(): raise RuntimeError("VIDEO_OPEN_FAILED")
    count=0
    try:
        while True:
            ok,img=cap.read()
            if not ok: break
            if img.shape[:2]!=(info["height"],info["width"]): raise RuntimeError("FRAME_GEOMETRY_CHANGED")
            yield count,img
            count+=1
    finally: cap.release()
    if count!=info["frames"]: raise RuntimeError("DECODE_FRAME_COUNT_MISMATCH")

def timestamps(path):
    result=subprocess.run(["ffprobe","-v","error","-select_streams","v:0","-show_entries",
                           "frame=best_effort_timestamp_time","-of","json",str(path)],
                          capture_output=True,text=True,check=True)
    times=[float(x["best_effort_timestamp_time"]) for x in json.loads(result.stdout)["frames"]]
    if not times or any(not math.isfinite(x) for x in times) or any(a>=b for a,b in zip(times,times[1:])):
        raise RuntimeError("VIDEO_TIMESTAMPS_UNSUPPORTED")
    return [x-times[0] for x in times]

def encode_image(img):
    ok,data=cv().imencode(".png",img)
    if not ok: raise RuntimeError("IMAGE_ENCODE_FAILED")
    return data.tobytes()

def ocr(img, *, languages="chi_sim+chi_tra+jpn+eng", psm=11):
    """Real Tesseract TSV OCR; errors or missing language packs fail closed."""
    data=encode_image(img)
    p=subprocess.run(["tesseract","stdin","stdout","-l",languages,"--psm",str(psm),"tsv"],
                     input=data,capture_output=True,timeout=30,check=True)
    words=[]
    for row in csv.DictReader(io.StringIO(p.stdout.decode("utf-8")),delimiter="\t"):
        text=row.get("text","").strip()
        conf=float(row.get("conf","-1"))
        if not text or conf<0: continue
        x,y,w,h=(int(row[k]) for k in ("left","top","width","height"))
        if w<=0 or h<=0: continue
        words.append({"text":text,"confidence":conf/100,"box":[x,y,x+w,y+h]})
    return words

def load_templates(root):
    root=Path(root)
    paths=sorted(p for p in root.glob("*") if p.suffix.lower() in {".png",".jpg",".jpeg",".webp"})
    if not paths: raise RuntimeError("LOGO_TEMPLATE_ASSETS_REQUIRED")
    out=[]
    for p in paths:
        im=cv().imread(str(p),cv().IMREAD_GRAYSCALE)
        if im is None or min(im.shape)<8 or float(im.std())<1: raise RuntimeError("INVALID_LOGO_TEMPLATE")
        out.append((p.stem,im))
    return out

def match_logos(img,templates,threshold=.86):
    """Search multiple scales across the entire frame, including moving logos."""
    c=cv(); gray=c.cvtColor(img,c.COLOR_BGR2GRAY); h,w=gray.shape
    result=[]
    for name,t in templates:
        hits=[]
        for scale in (.4,.6,.8,1,1.25,1.5,2,2.5):
            tw,th=round(t.shape[1]*scale),round(t.shape[0]*scale)
            if min(tw,th)<8 or tw>w or th>h: continue
            scaled=c.resize(t,(tw,th),interpolation=c.INTER_AREA if scale<1 else c.INTER_LINEAR)
            scores=c.matchTemplate(gray,scaled,c.TM_CCOEFF_NORMED)
            _,score,_,(x,y)=c.minMaxLoc(scores)
            if score>=threshold: hits.append({"name":name,"confidence":float(score),"box":[x,y,x+tw,y+th]})
        if hits: result.append(max(hits,key=lambda d:d["confidence"]))
    return result

def box_pixels(box,width,height):
    if not isinstance(box,list) or len(box)!=4 or any(not isinstance(n,(int,float)) or not math.isfinite(n) for n in box):
        raise ValueError("INVALID_BBOX")
    a,b,c,d=box
    if not (0<=a<c<=1000 and 0<=b<d<=1000): raise ValueError("INVALID_NORMALIZED_BBOX")
    return [max(0,int(a*width/1000)),max(0,int(b*height/1000)),min(width,math.ceil(c*width/1000)),min(height,math.ceil(d*height/1000))]

def inpaint_frame(img, overlays, *, attempt=1):
    """Use bounded local masks; never black out or cover the whole scene."""
    import numpy as np
    c=cv(); h,w=img.shape[:2]; mask=np.zeros((h,w),dtype=np.uint8)
    for item in overlays:
        if item.get("kind") not in {"subtitle","logo","account_id","title","ui","safety"}: raise ValueError("UNKNOWN_OVERLAY_KIND")
        x0,y0,x1,y1=box_pixels(item["box"],w,h)
        pad=min(18,2+2*attempt)
        mask[max(0,y0-pad):min(h,y1+pad),max(0,x0-pad):min(w,x1+pad)]=255
    if not mask.any(): return img.copy()
    if np.count_nonzero(mask)/mask.size>.20: raise RuntimeError("MASK_TOO_LARGE_FOR_SAFE_REPAIR")
    method=c.INPAINT_TELEA if attempt%2 else c.INPAINT_NS
    repaired=c.inpaint(img,mask,min(12,3+attempt),method)
    # Preserve the rest of the image exactly before re-encoding.
    repaired[mask==0]=img[mask==0]
    for item in overlays:
        if item["kind"]!="safety": continue
        from PIL import Image, ImageDraw, ImageFont
        from .fonts import find_font_face
        text=item.get("translation","")
        if not text: raise RuntimeError("SAFETY_TRANSLATION_REQUIRED")
        x0,y0,x1,y1=box_pixels(item["box"],w,h)
        path,idx=find_font_face()
        image=Image.fromarray(c.cvtColor(repaired,c.COLOR_BGR2RGB)); draw=ImageDraw.Draw(image)
        fit=None
        for size in range(min(56,y1-y0),13,-1):
            f=ImageFont.truetype(str(path),size,index=idx or 0)
            box=draw.textbbox((0,0),text,font=f,stroke_width=2)
            if box[2]-box[0]<=x1-x0 and box[3]-box[1]<=y1-y0: fit=(f,box); break
        if not fit: raise RuntimeError("SAFETY_TRANSLATION_DOES_NOT_FIT")
        f,box=fit
        draw.text((x0-box[0],y0-box[1]),text,font=f,fill="white",stroke_width=2,stroke_fill="black")
        repaired=c.cvtColor(np.array(image),c.COLOR_RGB2BGR)
    return repaired

def clean_video(source, output, rows, *, attempt):
    """Repair per-frame with actual geometry. CFR-only; VFR is blocked."""
    from .media import ffprobe
    from .preprocess_gate import probe
    info=ffprobe(source); original=probe(source); ts=timestamps(source)
    rate=info["fps"]
    if rate<=0 or len(ts)!=original["frames"] or any(abs(t-i/rate)>.003 for i,t in enumerate(ts)):
        raise RuntimeError("VFR_CLEANING_UNSUPPORTED")
    if [r["id"] for r in rows]!=list(range(len(ts))): raise RuntimeError("MISSING_FRAME_PLAN")
    w,h=info["width"],info["height"]
    output=Path(output)
    cmd=["ffmpeg","-v","error","-xerror","-y","-f","rawvideo","-pix_fmt","bgr24","-s",f"{w}x{h}",
         "-r",info["fps_expr"],"-i","-","-i",str(source),"-map","0:v:0","-map","1:a?",
         "-c:v","libx264","-crf","17","-pix_fmt","yuv420p","-c:a","copy","-movflags","+faststart",str(output)]
    proc=subprocess.Popen(cmd,stdin=subprocess.PIPE,stderr=subprocess.DEVNULL)
    try:
        from collections import deque
        from itertools import islice
        from .v11_temporal_repair import temporal_repair
        stream=iter(frame_stream(source))
        radius=2 if attempt<=2 else 4
        queue=deque(islice(stream,radius+1))
        past=deque(maxlen=radius)
        while queue:
            i,img=queue.popleft()
            neighbors=[(other,rows[j]["overlays"]) for j,other in (*past,*queue)]
            repaired=temporal_repair(img,rows[i]["overlays"],neighbors,attempt=attempt)
            proc.stdin.write(repaired.tobytes())
            past.append((i,img))
            nxt=next(stream,None)
            if nxt is not None:queue.append(nxt)
        proc.stdin.close()
        if proc.wait()!=0: raise RuntimeError("REPAIR_ENCODE_FAILED")
    except BaseException:
        proc.kill(); proc.wait(); output.unlink(missing_ok=True); raise
    result=probe(output)
    if (result["width"],result["height"],result["frames"])!=(w,h,original["frames"]):
        output.unlink(missing_ok=True); raise RuntimeError("REPAIR_GEOMETRY_OR_COUNT_FAIL")
    return str(output)
