import json
import subprocess
import wave
from pathlib import Path
import pytest
from foodvideocreator import v11_voice_recovery as v

def request():
    return {"profile":{"model":v.MODELS[0],"voice_name":"Puck","style":"自然な日本語。早口にしない。"},"lines":[{"id":"a","text":"料理の正体。"},{"id":"b","text":"二つ目の文章！"}]}

def write_wave(path):
    with wave.open(str(path),"wb") as f:
        f.setnchannels(1); f.setsampwidth(2); f.setframerate(24000)
        f.writeframes(b"\x01\x01"*2400)

def test_timeout_switches_model_and_resume_keeps_verified_wave(tmp_path,monkeypatch):
    seen=[]
    def fake(provider,**kw):
        p=json.loads(kw["input"]); seen.append(p)
        if p["text"]=="料理の正体。" and p["profile"]["model"]==v.MODELS[0]:
            raise subprocess.TimeoutExpired(provider,kw["timeout"])
        if p["text"]=="二つ目の文章！":
            return subprocess.CompletedProcess(provider,1,"","temporary problem")
        write_wave(p["output_path"])
        return subprocess.CompletedProcess(provider,0,json.dumps({"provider":"gemini","model":p["profile"]["model"],"voice_name":"Puck"}),"")
    monkeypatch.setattr(v.subprocess,"run",fake)
    req=request()
    state=v.run_recovery(req,tmp_path,["fake"],timeout=1)
    assert state["status"]=="BLOCKED" and state["missing"]==["b"]
    assert seen[0]["profile"]["model"]!=seen[1]["profile"]["model"]
    assert all(p["profile"]["voice_name"]=="Puck" and p["profile"]["style"]==req["profile"]["style"] for p in seen)
    original=v.file_hash(tmp_path/"a.wav")
    seen.clear()
    def success(provider,**kw):
        p=json.loads(kw["input"]); seen.append(p)
        write_wave(p["output_path"])
        return subprocess.CompletedProcess(provider,0,json.dumps({"provider":"gemini","model":p["profile"]["model"],"voice_name":"Puck"}),"")
    monkeypatch.setattr(v.subprocess,"run",success)
    state=v.run_recovery(req,tmp_path,["fake"],timeout=1)
    assert state["status"]=="COMPLETE"
    assert [p["text"] for p in seen]==["二つ目の文章！"]
    assert original==v.file_hash(tmp_path/"a.wav")
    (tmp_path/"a.wav").write_bytes(b"bad")
    seen.clear()
    state=v.run_recovery(req,tmp_path,["fake"],timeout=1)
    assert state["status"]=="COMPLETE"
    assert [p["text"] for p in seen]==["料理の正体。"]
    req["lines"][0]["text"]="変更した文章。"
    with pytest.raises(ValueError,match="locked script"):
        v.run_recovery(req,tmp_path,["fake"],timeout=1)

def test_credential_problem_stops_bounded_job(tmp_path,monkeypatch):
    seen=[]
    def fake(provider,**kw):
        seen.append(kw["input"])
        return subprocess.CompletedProcess(provider,1,"","API_KEY_INVALID")
    monkeypatch.setattr(v.subprocess,"run",fake)
    state=v.run_recovery(request(),tmp_path,["fake"],timeout=1)
    assert len(seen)==1
    assert state["status"]=="BLOCKED" and state["missing"]==["a","b"]
