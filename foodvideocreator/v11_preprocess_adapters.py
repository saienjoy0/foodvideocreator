"""Production adapter commands for the v11 preprocessing boundary.

Gemini sees actual frame batches and audio; independent inspection uses a
different model plus Tesseract, optionally actual logo templates. A failure
or incomplete response stops the job, never substitutes fabricated evidence.
"""
from __future__ import annotations
import argparse
import json
import os
import math
import subprocess
import sys
import tempfile
from pathlib import Path
from .preprocess_gate import CHECKS,DETECTORS,probe,sha
from .v11_frame_tools import frame_stream,timestamps,encode_image,ocr,load_templates,match_logos,box_pixels,clean_video
from .v11_gemini import GeminiJSON
from .v11_ocr_align import named_box,align,japanese_translation

KINDS={"subtitle","logo","account_id","title","ui","safety"}
SCENES={"content","product","outro","black"}
FRAME_CHECKS=("chinese_text","platform_logo","account_id","outro","repair_artifacts","safety_notice","framing")
GLOBAL_CHECKS=("content_preserved","timeline","audio_sync","transcript_complete")
FINAL_FRAME=("approved_subtitle_only","original_overlay_absent","repair_artifacts","safety_notice","framing")

def _authorized():
    if os.getenv("FVC_MEDIA_EDIT_AUTHORIZED")!="1": raise RuntimeError("AUTHORIZED_MEDIA_REQUIRED")

def _models(inspect=False):
    primary=os.getenv("FVC_ANALYZE_MODEL","gemini-2.5-flash")
    second=os.getenv("FVC_INSPECT_MODEL","gemini-3-flash-preview")
    if inspect and primary==second: raise RuntimeError("INDEPENDENT_MODEL_REQUIRED")
    return GeminiJSON(second if inspect else primary)

def batches(path,size=12):
    if not 1<=size<=24: raise ValueError("frame batch size")
    batch=[]
    for i,img in frame_stream(path):
        batch.append((i,img))
        if len(batch)==size:
            yield batch
            batch=[]
    if batch: yield batch

def _parts(client,batch):
    import cv2
    out=[]
    for i,img in batch:
        ok,enc=cv2.imencode(".jpg",img,[cv2.IMWRITE_JPEG_QUALITY,91])
        if not ok: raise RuntimeError("FRAME_IMAGE_ENCODING_FAILED")
        out += [f"Frame ID {i}",client.part(enc.tobytes(),"image/jpeg")]
    return out

def rows_exact(result,ids):
    rows=result.get("frames")
    if not isinstance(rows,list) or any(not isinstance(r,dict) or type(r.get("id")) is not int for r in rows):
        raise RuntimeError("FRAME_RESULT_INVALID")
    if sorted(r["id"] for r in rows)!=list(ids): raise RuntimeError("FRAME_COVERAGE_INCOMPLETE")
    return sorted(rows,key=lambda x:x["id"])

def _validate_source_batch(result,batch,evidence):
    for r,(_,img),obs in zip(result,batch,evidence):
        r["source_ocr"]=obs["ocr"]
        if r.get("scene") not in SCENES or r.get("uncertain") is not False or not isinstance(r.get("overlays"),list):
            raise RuntimeError("SOURCE_FRAME_UNCERTAIN")
        r["subject_box"]=named_box(r["subject_box"])
        box_pixels(r["subject_box"],img.shape[1],img.shape[0])
        for item in r["overlays"]:
            if item.get("kind") not in KINDS or not isinstance(item.get("text"),str) or not isinstance(item.get("translation"),str):
                raise RuntimeError("SOURCE_OVERLAY_INVALID")
            if not 0<=float(item["confidence"])<=1: raise RuntimeError("SOURCE_CONFIDENCE_INVALID")
            item["box"]=named_box(item["box"])
            box_pixels(item["box"],img.shape[1],img.shape[0])
            if item["kind"] in {"subtitle","title","safety","account_id"} and item["text"]:
                item["box"],item["bbox_source"]=align(item["text"],obs["ocr"],img.shape[1],img.shape[0],item["box"])
                box_pixels(item["box"],img.shape[1],img.shape[0])
            if item["kind"] in {"subtitle","title","safety"} and (not item["text"].strip() or not japanese_translation(item["translation"])):
                raise RuntimeError("SCREEN_TEXT_TRANSLATION_MISSING")

def _source_frames(client,path):
    rows=[]
    size=int(os.getenv("FVC_FRAME_BATCH","12"))
    for batch in batches(path,size):
        ids=[i for i,_ in batch]
        prompt=("Inspect every actual image, not a sample. Frames are ordered and individually labelled. "
        "Return JSON {frames:[{id:integer,scene:'content'|'product'|'outro'|'black',subject_box:{left:number,top:number,right:number,bottom:number},overlays:["
        "{kind:'subtitle'|'logo'|'account_id'|'title'|'ui'|'safety',box:{left:number,top:number,right:number,bottom:number} "
        "normalized 0..1000,text:string,translation:string in Japanese,confidence:number}],uncertain:boolean}]}. "
        "Subject_box is normalized 0..1000 and must enclose all important hands, utensils, ingredients and finished product for this frame. For ambiguous subject return {left:0,top:0,right:1000,bottom:1000}. Never use arrays for any box. Detect tiny or moving Chinese captions, added titles, platform marks and account IDs over the entire image. "
        "Do not confuse natural writing on ingredients, tools or packaging with added overlays. "
        "Preserve safety warnings by marking safety and translating exactly. Do not invent text or a box. "
        "Scene product means final finished product shown, not an ingredient. Outro means actual advertising/follow/search UI. "
        "Black means actually blank black frame. Mark uncertain if an overlay or scene cannot be resolved. "
        "Return every frame ID once: "+str(ids))
        evidence=[{"id":i,"ocr":ocr(img,psm=11)} for i,img in batch]
        prompt+=" OCR evidence (may contain mistakes): "+json.dumps(evidence,ensure_ascii=False)+" Consider visible Chinese text even if classified as a title rather than subtitle; report every added text region with original and Japanese translation."
        prompt+=" 翻訳対象の subtitle・title・safety は実際に読めた原文と自然な日本語訳を必ず両方返す。英語訳や空欄は禁止。文字を含まない装飾は logo、プラットフォームの操作表示は ui、IDは account_id として実物に即して分類する。読めない原文を創作せず uncertain=true とする。"
        parts=_parts(client,batch)
        for attempt in range(3):
            # Re-inspect the actual full batch on a translation-specific failure.
            # Never cache a rejected response, drop an overlay, or invent text.
            retry_prompt=prompt if attempt==0 else prompt+(
                "\n前回は画面文字の原文または日本語訳が欠けていた。実画像とOCRを再確認し、全フレームIDを返す。"
                "中国語原文を正確に転記し、translation は日本語のみ。英語で答えない。"
                "ロゴやID、タイトル、安全表示を誤分類しない。確認できない文字は uncertain=true。"
                "再確認回数: "+str(attempt))
            result=rows_exact(client.ask(retry_prompt,parts,checkpoint=True),ids)
            try:
                _validate_source_batch(result,batch,evidence)
            except RuntimeError as exc:
                if str(exc)!="SCREEN_TEXT_TRANSLATION_MISSING" or attempt==2:raise
                continue
            client.remember()
            break
        rows.extend(result)
    return rows

def _audio(client,path,info,work,*,repair=False):
    from .v11_audio import measure_audio,audible
    if not info["audio"]: return {"status":"NO_AUDIO","segments":[],"keep":False,"windows":[],"stats":None}
    stats=measure_audio(path)
    windows=[]; speech=[]
    duration=info["duration"]; step=20
    for start in range(0,math.ceil(duration),step):
        end=min(duration,start+step)
        if end<=start: continue
        wav=Path(work)/"source_audio_chunk.wav"
        subprocess.run(["ffmpeg","-v","error","-xerror","-y","-ss",str(start),"-t",str(end-start),"-i",str(path),
                        "-map","0:a:0","-ac","1","-ar","16000","-c:a","pcm_s16le",str(wav)],check=True)
        prompt=("Listen to the entire attached actual audio, including quiet sounds. Return only JSON: "
          "{complete:true,has_speech:boolean,meaningful_sound:boolean,chinese_narration_dominant:boolean,"
          "segments:[{start:number,end:number,original:string,translation:string,language:string,status:'heard'|'unintelligible'}]}. "
          "Times relative to this audio. Distinguish speech from cooking/ambient sounds and music. Transcribe Chinese verbatim "
          "and translate Japanese; do not guess. Mark unintelligible explicitly, never invent words. "
          "No speech requires an empty segments list. For continuous narration indicate dominant; short conversation is not dominant. "
          "翻訳欄 translation は必ず日本語で書く。英語訳・中国語の原文の繰り返しは禁止。")
        if repair:prompt+=" Independent inspection flagged incomplete or inaccurate transcription. Re-listen from scratch, cover every audible speech interval, mark uncertain words unintelligible rather than guessing, and translate heard words into Japanese only."
        part=client.part(wav.read_bytes(),"audio/wav")
        result=client.ask(prompt,[part],checkpoint=True)
        if any(x.get("status")=="heard" and not japanese_translation(x.get("translation")) for x in result.get("segments",[]) if isinstance(x,dict)):
            result=client.ask(prompt+" The previous translation language was invalid. Listen again. Return Japanese translation, not English.",[part],checkpoint=True)
        if result.get("complete") is not True or any(type(result.get(k)) is not bool for k in ("has_speech","meaningful_sound","chinese_narration_dominant")) or not isinstance(result.get("segments"),list):
            raise RuntimeError("AUDIO_TRANSCRIPT_INCOMPLETE")
        if result["has_speech"] and not result["segments"]: raise RuntimeError("AUDIO_SPEECH_UNTRANSCRIBED")
        if not result["has_speech"] and result["segments"]: raise RuntimeError("AUDIO_SPEECH_INCONSISTENT")
        for x in result["segments"]:
            a,b=float(x["start"]),float(x["end"])
            if not 0<=a<b<=end-start+.25 or x.get("status") not in {"heard","unintelligible"} or not isinstance(x.get("language"),str):
                raise RuntimeError("AUDIO_TRANSCRIPT_INVALID")
            if x["status"]=="heard" and (not x.get("original") or not japanese_translation(x.get("translation"))):
                raise RuntimeError("AUDIO_TRANSLATION_MISSING")
            speech.append({**x,"start":start+a,"end":min(duration,start+b)})
        client.remember()
        windows.append({"start":start,"end":end,"speech":result["has_speech"],"meaningful":result["meaningful_sound"],
                        "zh_dominant":result["chinese_narration_dominant"]})
    dominant=sum(x["end"]-x["start"] for x in windows if x["zh_dominant"])>duration*.60
    measured=audible(stats)
    # Do not silently drop quiet but meaningful sound if signal and semantic QA conflict.
    if not measured and any(x["meaningful"] for x in windows) and not dominant:
        raise RuntimeError("QUIET_MEANINGFUL_AUDIO_REQUIRES_REVIEW")
    return {"status":"SPEECH" if speech else "NO_SPEECH","segments":speech,"windows":windows,
            "stats":stats,"keep":measured and not dominant,"zh_dominant":dominant}

def _spans(rows,ts,duration):
    valid=[r["scene"] not in {"outro","black"} for r in rows]
    if not any(valid): raise RuntimeError("NO_VALID_CONTENT")
    spans=[]; a=None
    for i,keep in enumerate(valid+[False]):
        if keep and a is None:a=i
        if not keep and a is not None:
            spans.append([ts[a],ts[i] if i<len(ts) else duration]);a=None
    if any(b<=a for a,b in spans): raise RuntimeError("INVALID_CONTENT_SPAN")
    return spans

def _screen_tracks(rows,ts,duration,source_index):
    tracks=[]; active={}
    for i,r in enumerate(rows):
        current={}
        for x in r["overlays"]:
            if x["kind"] not in {"subtitle","title","safety"}:continue
            key=(x["kind"],x["text"],x["translation"])
            if key in active:
                track=active[key];track["end"]=ts[i+1] if i+1<len(ts) else duration
            else:
                track={"source_index":source_index,"kind":x["kind"],"original":x["text"],"translation":x["translation"],
                       "start":ts[i],"end":ts[i+1] if i+1<len(ts) else duration}
                tracks.append(track)
            current[key]=track
        active=current
    return tracks

def analyze(payload):
    _authorized()
    client=_models()
    work=Path(payload["job_dir"]);work.mkdir(parents=True,exist_ok=True)
    clips=[]; screen=[]; speech=[]; plans=[]; audio=[]
    previous=payload.get("previous_analysis") if payload.get("repair_reason")=="transcript_complete" else None
    if previous is not None and (previous.get("source_sha256")!=[s["sha256"] for s in payload["sources"]] or len(previous.get("frame_plans",[]))!=len(payload["sources"])):
        raise RuntimeError("REANALYSIS_SOURCE_MISMATCH")
    opening=ending=False
    from .media import ffprobe
    for idx,s in enumerate(payload["sources"]):
        p=Path(s["path"])
        if sha(p)!=s["sha256"]: raise RuntimeError("SOURCE_HASH_CHANGED")
        info=probe(p); ts=timestamps(p)
        if previous is not None:
            old=previous["frame_plans"][idx];plan=Path(old["path"]).resolve()
            if not plan.is_relative_to(work.resolve()) or sha(plan)!=old["sha256"]:raise RuntimeError("REANALYSIS_PLAN_CHANGED")
            rows=json.loads(plan.read_text())
        else:rows=_source_frames(client,p)
        if len(rows)!=info["frames"] or len(ts)!=len(rows): raise RuntimeError("SOURCE_COVERAGE_INCOMPLETE")
        spans=_spans(rows,ts,info["duration"])
        au=_audio(client,p,info,work,repair=previous is not None);audio.append(au)
        valid=[i for i,r in enumerate(rows) if r["scene"] not in {"black","outro"}]
        if idx==0: opening=any(rows[i]["scene"]=="product" for i in valid if ts[i]<min(3,info["duration"]))
        ending=any(rows[i]["scene"]=="product" for i in valid if ts[i]>=max(0,spans[-1][1]-15))
        # Preserve the subject, never stretch. Full-width fallback is safer than
        # an unverified crop. The independent inspector still checks framing.
        from .v11_framing import framing
        crop=framing(rows,info["width"],info["height"])
        clips.append({"start":spans[0][0],"end":spans[-1][1],"intervals":spans,**crop,"keep_audio":au["keep"]})
        screen.extend(_screen_tracks(rows,ts,info["duration"],idx))
        speech.extend({**x,"source_index":idx} for x in au["segments"])
        f=work/f"source_{idx:03d}_frames.json";f.write_text(json.dumps(rows,ensure_ascii=False),encoding="utf-8")
        plans.append({"path":str(f),"sha256":sha(f),"frames":len(rows)})
    from .preprocess_render import make_timeline
    timeline,speed=make_timeline(clips,opening,ending)
    first=ffprobe(payload["sources"][0]["path"])
    return {"source_sha256":[s["sha256"] for s in payload["sources"]],"audio_expected":any(x["keep"] for x in audio),
            "screen_text":screen,"speech":speech,"transcript_status":"PASS","audio_analysis":audio,
            "clips":clips,"opening_product":opening,"ending_product":ending,"fps":first["fps"],
            "timeline":[{"source_index":i,"start":a,"end":b} for i,a,b in timeline],"frame_plans":plans,
            "analysis_model":client.model,"api_calls":client.calls,"cache_hits":getattr(client,"cache_hits",0)}

def clean(payload):
    _authorized()
    work=Path(payload["work_dir"]);work.mkdir(parents=True,exist_ok=True)
    paths=[]
    for i,(s,plan) in enumerate(zip(payload["sources"],payload["analysis"]["frame_plans"],strict=True)):
        if sha(s["path"])!=s["sha256"] or sha(plan["path"])!=plan["sha256"]:
            raise RuntimeError("CLEAN_INPUT_HASH_MISMATCH")
        rows=json.loads(Path(plan["path"]).read_text())
        paths.append(clean_video(s["path"],work/f"clean_{i:03d}.mp4",rows,attempt=payload["attempt"]))
    return {"clips":paths,"source_sha256":[s["sha256"] for s in payload["sources"]]}

def _inspect_frames(client,path,analysis,required,final=False,approved=None):
    coverage={k:[] for k in DETECTORS}; failures=[]; seen=[]
    template_dir=os.getenv("FVC_LOGO_TEMPLATES")
    templates=load_templates(template_dir) if template_dir else []
    for batch in batches(path,int(os.getenv("FVC_FRAME_BATCH","12"))):
        ids=[i for i,_ in batch]
        observations=[]
        for i,img in batch:
            words=ocr(img,psm=11)
            logos=match_logos(img,templates) if templates else []
            observations.append({"id":i,"ocr":words,"template_hits":logos})
            coverage["ocr"].append(i)
            if logos:
                failures.extend({"frame":i,"kind":"logo_template_hit",**hit} for hit in logos)
        prompt=("Independently inspect every actual output frame. OCR observations are evidence, not authoritative. "
                "Look for residual Chinese overlays, account IDs, logos including moving/translucent marks, "
                "advertising screens, broken inpainting, blur/mosaic hiding, changed subject, and wrong framing. "
                "Natural writing on real objects is not an added overlay. The translated safety labels must be retained. "
                "If any check cannot be evaluated, return UNKNOWN, never PASS. "
                "For final video, allow only approved Japanese subtitle text and approved opening thumbnail (plus safety labels). "
                "Return {frames:[{id:integer,checks:{"+",".join(k+":'PASS'|'FAIL'|'UNKNOWN'" for k in required)
                +"},logo_checked:true,findings:[{kind:string,box:[0..1000,0..1000,0..1000,0..1000],reason:string,confidence:number}]}]}. "
                "Review all frame IDs: "+str(ids)+" OCR evidence: "+json.dumps(observations,ensure_ascii=False)
                +" Safety notices: "+json.dumps([x for x in analysis.get("screen_text",[]) if x.get("kind")=="safety"],ensure_ascii=False)
                +" Approved final text: "+json.dumps(approved or {},ensure_ascii=False))
        rows=rows_exact(client.ask(prompt,_parts(client,batch),checkpoint=True),ids)
        batch_pass=True
        for r in rows:
            i=r["id"]
            if r.get("logo_checked") is not True or not isinstance(r.get("findings"),list):
                raise RuntimeError("INDEPENDENT_FRAME_CHECK_INCOMPLETE")
            coverage["logo"].append(i);coverage["visual"].append(i)
            failed=[k for k in required if (r.get("checks") or {}).get(k)!="PASS"]
            if failed: failures.append({"frame":i,"kind":"frame_check","checks":failed})
            if failed or r["findings"] or observations[ids.index(i)]["template_hits"]:batch_pass=False
            failures.extend({"frame":i,**f} for f in r["findings"])
            seen.append({"frame":i,"checks":r.get("checks"),"ocr":observations[ids.index(i)]["ocr"]})
        if batch_pass:client.remember()
    return coverage,failures,seen

def inspect(payload):
    _authorized()
    path=Path(payload["video"]); info=probe(path)
    if sha(path)!=payload["sha256"]: raise RuntimeError("INSPECT_HASH_MISMATCH")
    client=_models(True); analysis=payload["analysis"]
    cov,findings,frames=_inspect_frames(client,path,analysis,FRAME_CHECKS)
    with tempfile.TemporaryDirectory(prefix="tic-inspect-") as tmp:
        parts=[client.overview(s["path"],tmp) for s in payload["sources"]]+[client.overview(path,tmp)]
        prompt=("Independently compare all original video overviews (in order) with last video (edited candidate). "
                "Verify that valid actions/content and order are preserved, only evidenced unwanted frames removed, "
                "audio sync is correct and transcript evidence covers every audible speech interval, with Chinese originals and Japanese translations, never English. Explicit unintelligible intervals are valid if genuinely unclear; do not require invented words. Respect the documented removal of dominant narration. Translated safety notices remain. "
                "If uncertain use UNKNOWN. Return {checks:{content_preserved:'PASS'|'FAIL'|'UNKNOWN',"
                "timeline:'PASS'|'FAIL'|'UNKNOWN',audio_sync:'PASS'|'FAIL'|'UNKNOWN',"
                "transcript_complete:'PASS'|'FAIL'|'UNKNOWN'},findings:[]}. "
                "Analysis evidence: "+json.dumps({k:v for k,v in analysis.items() if k not in {"frame_plans","api_calls","cache_hits"}},ensure_ascii=False))
        global_report=client.ask(prompt,parts,checkpoint=True)
        if global_report.get("findings")==[] and all((global_report.get("checks") or {}).get(k)=="PASS" for k in GLOBAL_CHECKS):client.remember()
    checks={k:"PASS" for k in CHECKS}
    for k in GLOBAL_CHECKS: checks[k]=(global_report.get("checks") or {}).get(k,"UNKNOWN")
    for f in findings:
        # Keep every unresolved finding fatal, but do not falsely blame every
        # detector for one localized finding. Unknown categories remain blocked.
        keys=f.get("checks") or ([f.get("kind")] if f.get("kind") in FRAME_CHECKS else [])
        if f.get("kind")=="logo_template_hit":keys=["platform_logo"]
        for k in keys:
            if k in FRAME_CHECKS:checks[k]="FAIL"
    if not isinstance(global_report.get("findings"),list): raise RuntimeError("GLOBAL_INSPECTION_INCOMPLETE")
    findings+=global_report["findings"]
    report={"sha256":sha(path),"coverage":cov,"checks":checks,"findings":findings,
            "frame_evidence":frames,"inspection_model":client.model,"api_calls":client.calls,"cache_hits":getattr(client,"cache_hits",0)}
    if any(len(cov[k])!=info["frames"] for k in DETECTORS): raise RuntimeError("INDEPENDENT_COVERAGE_MISMATCH")
    return report

def final(payload):
    from .media import ffprobe,_decoded_frame_hashes,_audio_start,audio_content_md5,verify_decode
    from .v11_admission import FINAL_CHECKS
    from .v11_config import config
    from PIL import Image
    import numpy as np
    path=Path(payload["video"]); body=Path(payload["approved_video_path"]); thumb=Path(payload["approved_thumbnail_path"])
    if sha(path)!=payload["sha256"] or sha(body)!=payload["approved_video_sha256"] or sha(thumb)!=payload["approved_thumbnail_sha256"]:
        raise RuntimeError("FINAL_INSPECTION_INPUT_SHA")
    info=ffprobe(body); out=ffprobe(path); fps=info["fps"]
    n=max(1,round(fps*config()["final"]["thumbnail_seconds"]))
    a,b=_decoded_frame_hashes(body),_decoded_frame_hashes(path)
    body_ok=b[n:]==a and len(b)==len(a)+n
    thumb_pixels=np.asarray(Image.open(thumb).convert("RGB").resize((out["width"],out["height"])),dtype=np.float32)
    prefix=[]
    for i,img in frame_stream(path):
        if i>=n: break
        prefix.append(float(np.abs(img[:,:,::-1].astype(np.float32)-thumb_pixels).mean()))
    thumb_ok=len(prefix)==n and max(prefix)<5.0 and len(set(b[:n]))==1
    audio_ok=audio_content_md5(body)==audio_content_md5(path)
    if info["audio_present"]:
        audio_ok=audio_ok and abs(_audio_start(path)-_audio_start(body)-n/fps)<=.002
    timeline_ok=body_ok and abs(out["duration"]-info["duration"]-n/fps)<=.5/fps
    client=_models(True)
    cov,findings,frames=_inspect_frames(client,path,payload["analysis"],FINAL_FRAME,final=True,approved=payload["approved_text"])
    checks={k:"UNKNOWN" for k in FINAL_CHECKS}
    for k,v in {"body_preserved":body_ok,"thumbnail_identity":thumb_ok,"thumbnail_at_start":thumb_ok,"audio_sync":audio_ok,"timeline":timeline_ok,"full_decode":verify_decode(path)["result"]=="PASS"}.items():
        checks[k]="PASS" if v else "FAIL"
    for k in FINAL_FRAME:
        checks[k]="PASS" if len(frames)==len(b) and all((f.get("checks") or {}).get(k)=="PASS" for f in frames) else "FAIL"
    return {"sha256":sha(path),"master_sha256":payload["master_sha256"],"approved_video_sha256":sha(body),"approved_thumbnail_sha256":sha(thumb),
            "coverage":cov,"checks":checks,"findings":findings,"frame_evidence":frames,"thumbnail_mae":prefix,"inspection_model":client.model}

def main(argv=None):
    p=argparse.ArgumentParser();p.add_argument("operation",choices=["analyze","clean","inspect","final"])
    a=p.parse_args(argv);payload=json.load(sys.stdin)
    try:
        if a.operation in {"analyze","inspect","final"}:
            from .v11_preflight import require
            require(require_authorization=a.operation!="final",allow_remote_spool=True)
        result=globals()[a.operation](payload)
        print(json.dumps(result,ensure_ascii=False));return 0
    except Exception as exc:
        # Never expose private frames, transcript or SDK response in shared logs.
        print("V11_ADAPTER_BLOCKED:"+type(exc).__name__+":"+str(exc)[:250],file=sys.stderr)
        return 2

if __name__=="__main__": raise SystemExit(main())
