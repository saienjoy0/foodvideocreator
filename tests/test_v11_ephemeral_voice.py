import json
import hashlib
import wave
import pytest
from foodvideocreator import v11_ephemeral_voice as runner
from foodvideocreator import v11_ephemeral_client as client
from foodvideocreator.v11_voice_transport import open_request,seal_result
from foodvideocreator.v11_voice_recovery import validate_request,wav_info

JOB="a"*32
SHA="b"*40
REQ={"profile":{"voice_name":"Puck","style":"自然な話速"},"lines":[{"id":"a001","text":"豆腐。"}]}

def test_ephemeral_exchange_and_integrity(tmp_path,monkeypatch):
    monkeypatch.setenv("GITHUB_RUN_ID","123")
    monkeypatch.setenv("GITHUB_SHA",SHA)
    root=tmp_path/"runner"
    session=runner.init(JOB,root)
    with pytest.raises(RuntimeError,match="IDENTITY_MISMATCH"):
        client.prepare(REQ,session,job=JOB,run_id=124,head_sha=SHA,root=tmp_path/"bad")
    with pytest.raises(RuntimeError,match="HASH_MISMATCH"):
        client.prepare(REQ,{**session,"public_sha256":"bad"},job=JOB,run_id=123,head_sha=SHA,root=tmp_path/"bad")
    local=tmp_path/"client"
    sealed=client.prepare(REQ,session,job=JOB,run_id=123,head_sha=SHA,root=local)
    req,key=open_request(json.loads(sealed.read_text()),(root/"private.pem").read_bytes())
    assert req==REQ
    wav=root/"wav";wav.mkdir()
    with wave.open(str(wav/"a001.wav"),"wb") as f:
        f.setparams((1,2,24000,0,"NONE","not compressed"))
        f.writeframes(b"\x01\x01"*2400)
    (wav/"manifest.json").write_text(json.dumps({"request_sha256":validate_request(req),"status":"COMPLETE","success":{"a001":{**wav_info(wav/"a001.wav"),"text_sha256":hashlib.sha256("豆腐。".encode()).hexdigest()}}}))
    result=seal_result(wav,JOB,key)
    assert client.recover(REQ,result,local)["status"]=="COMPLETE"
    with pytest.raises(RuntimeError,match="LOCKED"):
        client.recover({**REQ,"lines":[{"id":"a001","text":"別の文章。"}]},result,local)
    with pytest.raises(RuntimeError,match="ALREADY_PREPARED"):
        client.prepare(REQ,session,job=JOB,run_id=123,head_sha=SHA,root=local)


def test_collect_only_missing_and_preserve_valid_audio(tmp_path,monkeypatch):
    monkeypatch.setenv("GITHUB_RUN_ID","123")
    monkeypatch.setenv("GITHUB_SHA",SHA)
    full={**REQ,"lines":REQ["lines"]+[{"id":"a002","text":"次の文章。"}]}
    run=tmp_path/"runner";session=runner.init(JOB,run);local=tmp_path/"client"
    sealed=client.prepare(REQ,session,job=JOB,run_id=123,head_sha=SHA,root=local)
    req,key=open_request(json.loads(sealed.read_text()),(run/"private.pem").read_bytes())
    wav=run/"wav";wav.mkdir()
    with wave.open(str(wav/"a001.wav"),"wb") as f:
        f.setparams((1,2,24000,0,"NONE","not compressed"));f.writeframes(b"\x01\x01"*2400)
    info={**wav_info(wav/"a001.wav"),"text_sha256":hashlib.sha256("豆腐。".encode()).hexdigest()}
    (wav/"manifest.json").write_text(json.dumps({"request_sha256":validate_request(req),"status":"COMPLETE","success":{"a001":info}}))
    client.recover(REQ,seal_result(wav,JOB,key),local)
    target=tmp_path/"combined"
    first=client.collect(full,[local],target)
    assert first["missing_request"]["lines"]==[full["lines"][1]]
    assert first["status"]=="BLOCKED"
    before=(target/"a001.wav").stat().st_mtime_ns
    assert client.collect(full,[local],target)["missing_request"]["lines"]==[full["lines"][1]]
    assert (target/"a001.wav").stat().st_mtime_ns==before
    (target/"a001.wav").write_bytes(b"damaged")
    with pytest.raises(RuntimeError,match="PERSISTED_VOICE_INTEGRITY_FAIL"):client.collect(full,[local],target)
