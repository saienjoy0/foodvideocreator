"""Bounded live API smoke using synthetic inputs and ephemeral encryption keys.

No user material, key, plaintext audio, or SDK response is uploaded or logged.
This does not certify actual job transport, semantic accuracy or user assets.
"""
from __future__ import annotations
import json
import os
import sys
import tempfile
from pathlib import Path
from .v11_voice_recovery import run_recovery, wav_info, MODELS
from .v11_voice_transport import keygen, seal_request, open_request, seal_result, restore_result

def main():
    if not os.getenv("GEMINI_API_KEY","").strip():
        print("BLOCKED: GEMINI_API_KEY missing")
        return 2
    status={}
    with tempfile.TemporaryDirectory(prefix="tic-v11-smoke-") as tmp:
        root=Path(tmp)
        try:
            keygen(root/"private.pem",root/"public.pem")
            req={"profile":{"voice_name":"Puck","style":"自然な日本語で、早口にせず明瞭に読む。","model":MODELS[0]},
                 "lines":[{"id":"a001","text":"こんにちは。"}]}
            env,k=seal_request(req,(root/"public.pem").read_bytes())
            plain,runner_key=open_request(env,(root/"private.pem").read_bytes())
            if plain!=req or k!=runner_key:raise RuntimeError("transport mismatch")
            provider=[sys.executable,str(Path(__file__).resolve().parents[1]/"examples"/"gemini_voice_command.py")]
            result=run_recovery(plain,root/"wav",provider,timeout=60,max_seconds=250)
            status["tts"]=result["status"]
            if result["status"]=="COMPLETE":
                sealed=seal_result(root/"wav",env["job"],runner_key)
                restore_result(sealed,env["job"],k,root/"restored")
                status["encrypted_roundtrip"]="PASS" if wav_info(root/"restored/a001.wav")==wav_info(root/"wav/a001.wav") else "FAIL"
            else:
                status["tts_errors"]=list(result["failed"].values())
        except Exception as exc:status["tts_error_type"]=type(exc).__name__
        try:
            from .v11_gemini import GeminiJSON
            from PIL import Image
            im=root/"synthetic.png"
            Image.new("RGB",(96,96),"red").save(im)
            for label,model in (("analysis","gemini-2.5-flash"),("inspection_pro","gemini-2.5-pro"),("inspection_lite","gemini-2.5-flash-lite"),("inspection_3","gemini-3-flash-preview")):
                try:
                    g=GeminiJSON(model,max_calls=1)
                    response=g.ask('Identify the solid color in the image. Return JSON {"color":"red"} if red.',[g.image(im)])
                    status[label]="PASS" if response.get("color","").lower()=="red" else "FAIL"
                except Exception as exc:status[label]="BLOCKED:"+type(exc).__name__+":"+str(exc)[:100]
        except Exception as exc:status["media_error_type"]=type(exc).__name__
        try:
            from .v11_provider import GeminiAIProvider
            path=root/"restored/a001.wav"
            if not path.is_file():raise RuntimeError("TTS smoke prerequisite")
            q=GeminiAIProvider().verify_line(path,"こんにちは。",wav_info(path)["seconds"])
            status["speech_review"]="PASS" if q.get("matched") is True and q.get("natural_speed") is True else "FAIL"
        except Exception as exc:status["speech_review"]="BLOCKED:"+type(exc).__name__+":"+str(exc)[:100]
        try:
            from .v11_gemini import GeminiJSON
            g=GeminiJSON("gemini-2.5-flash",max_calls=1)
            q=g.ask('Search the web for the capital of Japan. Return JSON {"capital":"Tokyo"} with grounding.',search=True)
            status["search"]="PASS" if q.get("capital","").lower()=="tokyo" and q.get("_grounding") else "FAIL"
        except Exception as exc:status["search"]="BLOCKED:"+type(exc).__name__+":"+str(exc)[:100]
        try:
            from .v11_provider import GeminiImageProvider
            from PIL import Image,ImageDraw
            im=Image.new("RGB",(270,480),(230,210,160))
            ImageDraw.Draw(im).ellipse((45,140,225,320),fill=(210,20,20))
            im.save(root/"apple.png")
            attempts={}
            for model in ("gemini-3.1-flash-image-preview","gemini-2.5-flash-image","gemini-3-pro-image-preview"):
                os.environ["FVC_IMAGE_MODEL"]=model
                try:
                    GeminiImageProvider().reconstruct_food_background(root/"apple.png",root/"generated.png",{})
                    with Image.open(root/"generated.png") as im:
                        if im.size!=(1080,1920):raise RuntimeError("incorrect size")
                    status["image_generation"]="PASS"
                    status["image_model"]=model
                    break
                except Exception as exc:
                    attempts[model]=type(exc).__name__+":"+str(getattr(exc,"code",""))
            else:status["image_generation"]="BLOCKED"
            status["image_attempts"]=attempts
        except Exception as exc:status["image_generation"]="BLOCKED:"+type(exc).__name__
    print(json.dumps(status,ensure_ascii=False))
    return 0 if status.get("tts")=="COMPLETE" and all(status.get(x)=="PASS" for x in ("encrypted_roundtrip","analysis","speech_review","search","image_generation")) and any(status.get(x)=="PASS" for x in ("inspection_pro","inspection_lite","inspection_3")) else 2

if __name__=="__main__":raise SystemExit(main())
