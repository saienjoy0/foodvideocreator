import json
import subprocess
import wave
from pathlib import Path

import pytest
import numpy as np
import cv2
from PIL import Image
from foodvideocreator.v11_frame_tools import ocr,match_logos,inpaint_frame,clean_video,frame_stream
from foodvideocreator.v11_preprocess_adapters import rows_exact
from foodvideocreator.v11_voice_transport import keygen,seal_request,open_request,seal_result,restore_result
from foodvideocreator.v11_voice_schedule import render_voice_schedule
from foodvideocreator.v11_thumbnail import compose,strict_semantic

def test_real_ocr():
    img=np.full((200,640,3),255,np.uint8)
    cv2.putText(img,"TEST 123",(30,125),cv2.FONT_HERSHEY_SIMPLEX,2,(0,0,0),4)
    assert "TEST" in " ".join(x["text"] for x in ocr(img,languages="eng",psm=6))

def test_moving_logo_and_local_repair():
    rng=np.random.default_rng(1)
    tpl=rng.integers(0,256,(30,40),dtype=np.uint8)
    for x,y in [(15,20),(130,90)]:
        img=np.full((200,240,3),160,np.uint8)
        img[y:y+30,x:x+40]=tpl[:,:,None]
        hits=match_logos(img,[("synthetic",tpl)])
        assert hits[0]["box"]==[x,y,x+40,y+30]
        box=[1000*x/240,1000*y/200,1000*(x+40)/240,1000*(y+30)/200]
        out=inpaint_frame(img,[{"kind":"logo","box":box}])
        assert not np.array_equal(out,img)
        assert np.array_equal(out[-15:,-15:],img[-15:,-15:])
    with pytest.raises(RuntimeError):inpaint_frame(img,[{"kind":"logo","box":[0,0,1000,1000]}])

def test_real_frame_clean(tmp_path):
    src=tmp_path/"input.mp4";out=tmp_path/"clean.mp4"
    subprocess.run(["ffmpeg","-v","error","-y","-f","lavfi","-i","color=blue:size=160x284:rate=10","-t",".5".replace(".5","0.5"),"-c:v","libx264","-pix_fmt","yuv420p",str(src)],check=True)
    rows=[{"id":i,"overlays":[]} for i,_ in frame_stream(src)]
    assert len(rows)==5
    clean_video(src,out,rows,attempt=1)
    assert len(list(frame_stream(out)))==5
    with pytest.raises(RuntimeError):rows_exact({"frames":[{"id":0}]},[0,1])

def test_encrypted_transport_and_tamper(tmp_path):
    priv=tmp_path/"private.pem";pub=tmp_path/"public.pem";keygen(priv,pub)
    req={"profile":{"voice_name":"Puck","style":"自然な話速"},"lines":[{"id":"a1","text":"豆腐。"}]}
    env,key=seal_request(req,pub.read_bytes())
    assert open_request(env,priv.read_bytes())==(req,key)
    folder=tmp_path/"wav";folder.mkdir();(folder/"manifest.json").write_text("{}")
    (folder/"a1.wav").write_bytes(b"synthetic")
    result=seal_result(folder,env["job"],key)
    restore_result(result,env["job"],key,tmp_path/"restored")
    assert (tmp_path/"restored/a1.wav").read_bytes()==b"synthetic"
    from cryptography.exceptions import InvalidTag
    with pytest.raises(InvalidTag):restore_result(result,env["job"],b"x"*32,tmp_path/"wrong")

def test_voice_schedule_no_speed_change(tmp_path):
    data=np.full(12000,1000,dtype="<i2").tobytes()
    with wave.open(str(tmp_path/"a1.wav"),"wb") as f:
        f.setparams((1,2,24000,0,"NONE","not compressed"));f.writeframes(data)
    blocks=[{"start":1,"end":3,"lines":[{"id":"a1","text":"豆腐。"}]}]
    qa=lambda *args:{"matched":True,"natural_speed":True,"start":0,"end":.5}
    result=render_voice_schedule(blocks,tmp_path,tmp_path/"voice.wav",qa,4)
    assert result["speed_factor"]==1
    with wave.open(str(tmp_path/"voice.wav"),"rb") as f: samples=np.frombuffer(f.readframes(f.getnframes()),dtype="<i2")
    assert len(samples)==96000 and np.all(samples[:24000]==0) and np.all(samples[24000:36000]==1000) and np.all(samples[36000:]==0)
    blocks[0]["end"]=1.2
    with pytest.raises(RuntimeError,match="REAPPROVAL"):render_voice_schedule(blocks,tmp_path,tmp_path/"bad.wav",qa,4)

def test_thumbnail_actual_geometry(tmp_path):
    bg=tmp_path/"bg.png";Image.new("RGB",(1080,1920),(160,100,50)).save(bg)
    for n in ["REF_01_サムネ一覧.webp","REF_02_理想フォント.webp"]:Image.new("RGB",(400,600),"white").save(tmp_path/n)
    report=compose(bg,["昔の中国で","驚きの技!?","まさかの料理"],tmp_path/"thumb.jpg",tmp_path/"preview.jpg",tmp_path)
    assert report["geometry_result"]=="PASS" and report["no_horizontal_compression"]
    assert Image.open(tmp_path/"preview.jpg").size==(270,480)
    assert not strict_semantic({"result":"PASS","checks":{}},["style_match"])
