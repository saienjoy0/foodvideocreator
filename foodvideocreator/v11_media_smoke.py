"""Synthetic integration test; no user content or credentials in artifacts."""
from __future__ import annotations
import json
import os
import subprocess
import tempfile
from pathlib import Path
from .v11_media_transport import pack,unpack,seal_input,open_input,seal_output,open_output,INPUT_MAX,OUTPUT_MAX
from .v11_ephemeral_voice import init
from .v11_preprocess_adapters import _models,_source_frames,_audio,_inspect_frames,FRAME_CHECKS
from .preprocess_gate import probe
from .v11_frame_tools import ocr
from PIL import Image,ImageDraw,ImageFont

def main():
    with tempfile.TemporaryDirectory(prefix="tic-media-smoke-") as t:
        root=Path(t);job="a"*32
        sess=init(job,root/"runner")
        # Mandarin speech synthesized offline. This is not Gemini-generated evidence.
        wav=root/"speech.wav"
        subprocess.run(["espeak-ng","-v","cmn","-s","125","-w",str(wav),"你好。今天做豆腐。"],check=True,capture_output=True)
        img=Image.new("RGB",(360,640),(210,225,200));draw=ImageDraw.Draw(img)
        draw.rounded_rectangle((90,160,270,390),radius=20,fill=(245,242,220),outline=(130,120,90),width=4)
        font=ImageFont.truetype("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",30,index=2)
        draw.text((85,470),"今天做豆腐",font=font,fill=(10,10,10))
        image=root/"source.png";img.save(image)
        video=root/"synthetic.mp4"
        subprocess.run(["ffmpeg","-v","error","-y","-loop","1","-framerate","1","-i",str(image),"-i",str(wav),"-c:v","libx264","-pix_fmt","yuv420p","-c:a","aac","-shortest","-t","5",str(video)],check=True)
        raw=pack({"source_000.mp4":video},{"operation":"stage00","authorized":True,"sources":["source_000.mp4"]},INPUT_MAX)
        hdr,chunks,key=seal_input(raw,sess,job,os.environ["GITHUB_RUN_ID"],os.environ["GITHUB_SHA"])
        decoded,runner_key=open_input(hdr,chunks,(root/"runner/private.pem").read_bytes(),job,os.environ["GITHUB_RUN_ID"],os.environ["GITHUB_SHA"])
        assert raw==decoded and key==runner_key
        m=unpack(decoded,root/"input",INPUT_MAX)
        source=root/"input/source_000.mp4"
        info=probe(source)
        report={"encrypted_input":"PASS","frames":info["frames"]}
        try:
            g=_models()
            rows=_source_frames(g,source)
            report["video_analysis"]="PASS" if len(rows)==info["frames"] else "FAIL"
            report["screen_text_detected"]=any(x.get("text") and x.get("translation") for r in rows for x in r["overlays"] if x["kind"] in {"subtitle","title","safety"})
            report["source_overlay_kinds"]=sorted({x["kind"] for r in rows for x in r["overlays"]})
            report["source_ocr_detected"]=any(r.get("source_ocr") for r in rows)
        except Exception as e:report["video_analysis"]="BLOCKED:"+type(e).__name__+":"+str(e)[:100]
        try:
            a=_audio(_models(),source,info,root)
            report["speech_recognition"]="PASS" if any(s.get("original") and s.get("translation") for s in a["segments"]) else "FAIL"
        except Exception as e:report["speech_recognition"]="BLOCKED:"+type(e).__name__+":"+str(e)[:100]
        try:
            review=_models(True)
            cov,findings,seen=_inspect_frames(review,source,{"screen_text":[]},FRAME_CHECKS)
            report["independent_inspection"]="PASS" if all(sorted(v)==list(range(info["frames"])) for v in cov.values()) and len(seen)==info["frames"] else "FAIL"
            report["intentional_overlay_detected"]=bool(findings)
        except Exception as e:report["independent_inspection"]="BLOCKED:"+type(e).__name__+":"+str(e)[:100]
        p=root/"report.json";p.write_text(json.dumps(report))
        out=pack({"report.json":p},{"operation":"synthetic_smoke"},OUTPUT_MAX)
        assert open_output(seal_output(out,job,runner_key),job,key)==out
        report["encrypted_output"]="PASS"
        print(json.dumps(report,ensure_ascii=False))
        return 0 if all(report.get(k)=="PASS" for k in ("video_analysis","speech_recognition","independent_inspection")) and report.get("screen_text_detected") and report.get("intentional_overlay_detected") else 2

if __name__=="__main__":raise SystemExit(main())
