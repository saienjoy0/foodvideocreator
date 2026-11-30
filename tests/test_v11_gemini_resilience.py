import json
from types import SimpleNamespace
import pytest
from foodvideocreator import v11_gemini_resilience as r
from foodvideocreator import v11_gemini as g
from foodvideocreator import preprocess_gate as gate

def fake_client(tmp_path,monkeypatch,answers,model="gemini-2.5-flash"):
    monkeypatch.setenv("FVC_GEMINI_REMOTE_SPOOL",str(tmp_path/"spool"))
    monkeypatch.setenv("FVC_GEMINI_CHECKPOINT",str(tmp_path/"cache"))
    monkeypatch.setenv("FVC_GEMINI_MIN_INTERVAL","0")
    monkeypatch.setenv("FVC_GEMINI_RETRY_WAIT","45")
    client=g.GeminiJSON(model)
    client.remote_spool=""
    calls=[]
    def generate_content(**kwargs):
        calls.append(kwargs["model"])
        answer=answers.pop(0)
        if isinstance(answer,Exception):raise answer
        return SimpleNamespace(text=json.dumps(answer))
    client.client=SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
    client.types=SimpleNamespace(GenerateContentConfig=lambda **kw:kw)
    return client,calls

class RateError(Exception):
    code=429
    def __init__(self,delay=None):
        self.response=SimpleNamespace(headers={"Retry-After":str(delay)}) if delay is not None else None

def test_cache_only_explicitly_accepted_and_exact_request(tmp_path,monkeypatch):
    client,calls=fake_client(tmp_path,monkeypatch,[{"frames":[1]},{"frames":[2]},{"frames":[3]}])
    p=[(b"same","image/jpeg")]
    assert client.ask("inspect",p,checkpoint=True)=={"frames":[1]}
    # Unvalidated response is not remembered.
    assert client.ask("inspect",p,checkpoint=True)=={"frames":[2]}
    client.remember()
    assert client.ask("inspect",p,checkpoint=True)=={"frames":[2]}
    assert client.cache_hits==1 and len(calls)==2
    assert client.ask("inspect",[(b"different","image/jpeg")],checkpoint=True)=={"frames":[3]}
    assert len(calls)==3
    assert r.request_key("gemini-2.5-flash","inspect",p,False)!=r.request_key("gemini-3-flash-preview","inspect",p,False)

def test_bounded_rate_limit_and_retry_after(tmp_path,monkeypatch):
    client,calls=fake_client(tmp_path,monkeypatch,[RateError(),RateError(),RateError()])
    waits=[];monkeypatch.setattr(g.time,"sleep",waits.append)
    with pytest.raises(RuntimeError,match="GEMINI_RATE_LIMIT_DEFERRED"):client.ask("x")
    assert waits==[10,30] and len(calls)==3
    client,calls=fake_client(tmp_path,monkeypatch,[RateError(180)])
    with pytest.raises(RuntimeError,match="GEMINI_RATE_LIMIT_DEFERRED"):client.ask("x")
    assert len(calls)==1 and waits==[10,30]

def test_export_restore_source_bound_and_tamper_rejected(tmp_path):
    c=r.Checkpoint(tmp_path/"one")
    k=r.request_key("model","test",[(b"abc","image/jpeg")],False)
    c.put(k,{"response":"actual-test"})
    cp=tmp_path/"checkpoint.json";identity=[{"name":"source_000.mp4","sha256":"a"*64}]
    assert c.export(cp,identity)==1
    restored=r.Checkpoint(tmp_path/"two")
    assert restored.restore(cp,identity)==1 and restored.get(k)=={"response":"actual-test"}
    with pytest.raises(RuntimeError,match="SOURCE_MISMATCH"):restored.restore(cp,[{"name":"source_000.mp4","sha256":"b"*64}])
    x=json.loads(cp.read_text());x["entries"][0]["response"]["response"]="changed";cp.write_text(json.dumps(x))
    with pytest.raises(RuntimeError,match="CHECKPOINT_INVALID"):restored.restore(cp,identity)

def test_quota_deferral_reuses_exact_candidate_without_repair(tmp_path,monkeypatch):
    src=tmp_path/"source.mp4";src.write_bytes(b"source")
    calls=[];remaining=[True]
    def call(cmd,payload,timeout):
        calls.append(cmd)
        if cmd=="analyze":return {"source_sha256":[gate.sha(src)],"audio_expected":False,"screen_text":[],"speech":[],"transcript_status":"PASS","timeline":[{}]}
        if cmd=="render":
            from pathlib import Path
            Path(payload["output"]).write_bytes(b"render");return {"ok":True}
        if remaining.pop(0) if remaining else False:raise gate.AdapterBlocked("GEMINI_RATE_LIMIT_DEFERRED")
        return {"sha256":payload["sha256"],"coverage":{k:[0] for k in gate.DETECTORS},"checks":{k:"PASS" for k in gate.CHECKS},"findings":[]}
    monkeypatch.setattr(gate,"call",call)
    monkeypatch.setattr(gate,"mechanical",lambda p,a:({"frames":1},[]))
    args=([src],tmp_path/"job","analyze","render","inspect")
    state=gate.run_job(*args,attempts=3)
    assert state["status"]=="BLOCKED" and state["reason"]=="GEMINI_RATE_LIMIT_DEFERRED"
    assert calls==["analyze","render","inspect"]
    state=gate.run_job(*args,attempts=3)
    assert state["status"]=="PASS" and calls==["analyze","render","inspect","inspect"]
    assert state["attempts"][-1]["reused_candidate_from"]==1


def test_encrypted_resume_cross_session_reuses_only_authenticated_cache(tmp_path,monkeypatch):
    from pathlib import Path
    import base64
    from foodvideocreator import v11_media_client as c, v11_media_worker as w, v11_media_transport as t, v11_preflight
    from foodvideocreator.v11_ephemeral_voice import init
    src=tmp_path/"source.mp4";src.write_bytes(b"synthetic test")
    head="a"*40;oldjob="b"*32;newjob="c"*32
    monkeypatch.setenv("GITHUB_RUN_ID","1");monkeypatch.setenv("GITHUB_SHA",head)
    old=tmp_path/"old";sess=init(oldjob,tmp_path/"old_runner")
    c.prepare([src],sess,oldjob,1,head,old,authorized=True)
    rec=json.loads((old/"client.json").read_text())
    source_identity=[{"name":"source_000.mp4","sha256":gate.sha(src)}]
    cache=r.Checkpoint(tmp_path/"checkpoint_cache")
    k=r.request_key("gemini-2.5-flash","test",[(b"image","image/jpeg")],False)
    cache.put(k,{"validated":True})
    cp=tmp_path/"checkpoint.json";assert cache.export(cp,source_identity)==1
    st=tmp_path/"state.json"
    st.write_text(json.dumps({"status":"BLOCKED","checkpoint_entries":1,"sources":[{"path":"input/source_000.mp4","sha256":gate.sha(src)}],"attempts":[]}))
    raw=t.pack({"state.json":st,"checkpoint.json":cp},{"operation":"stage00","status":"BLOCKED","input_files":{n:{key:x[key] for key in ("sha256","size")} for n,x in rec["sources"].items()}},t.OUTPUT_MAX)
    previous=tmp_path/"result.enc";previous.write_bytes(t.seal_output(raw,oldjob,(old/"request.key").read_bytes()))
    monkeypatch.setenv("GITHUB_RUN_ID","2")
    new=tmp_path/"new";runner=tmp_path/"new_runner";sess=init(newjob,runner)
    c.prepare_resume(previous,old,sess,newjob,2,head,new,authorized=True)
    h=json.loads((new/"header.json").read_text())
    chunks=[base64.b64decode((new/f"part_{i:04d}.b64").read_bytes()) for i in range(len(h["chunks"]))]
    request,key=t.open_input(h,chunks,(runner/"private.pem").read_bytes(),newjob,2,head)
    monkeypatch.setattr(v11_preflight,"require",lambda:None)
    monkeypatch.setenv("FVC_GEMINI_CHECKPOINT","")
    monkeypatch.setenv("FVC_MEDIA_EDIT_AUTHORIZED","0")
    monkeypatch.setenv("FVC_PREPROCESS_CLEAN","")
    def run_job(sources,work,*args,**kw):
        import os
        assert r.Checkpoint(os.environ["FVC_GEMINI_CHECKPOINT"]).get(k)=={"validated":True}
        return {"status":"BLOCKED","sources":[{"path":str(sources[0]),"sha256":gate.sha(sources[0])}],"attempts":[],"reason":"GEMINI_RATE_LIMIT_DEFERRED"}
    monkeypatch.setattr(w,"run_job",run_job)
    status,output=w.execute(runner,request)
    assert status=="BLOCKED"
    ret=tmp_path/"new.enc";ret.write_bytes(t.seal_output(output,newjob,key))
    restored=c.restore(ret,new)
    state=json.loads(Path(restored["state_path"]).read_text())
    assert restored["status"]=="BLOCKED" and state["checkpoint_restored_entries"]==1 and state["checkpoint_entries"]==1
    (old/"result/checkpoint.json").write_text("{}")
    with pytest.raises(RuntimeError,match="RESTORED_FILE_CHANGED"):
        c.prepare_resume(previous,old,sess,newjob,2,head,tmp_path/"bad",authorized=True)


def test_stage00_long_cooldown_respects_retry_after_and_records_safe_diagnostics(tmp_path,monkeypatch):
    client,calls=fake_client(tmp_path,monkeypatch,[RateError(75),RateError(90),{"ok":True}])
    client.retry_wait=600;client.rate_floor=60
    waits=[];monkeypatch.setattr(g.time,"sleep",waits.append)
    assert client.ask("private prompt")=={"ok":True}
    assert waits==[75,120] and len(calls)==3
    events=[json.loads(line) for line in (client.cache.root/"rate_events.jsonl").read_text().splitlines()]
    assert [e["status"] for e in events]==[429,429]
    assert [e["retry_after_seconds"] for e in events]==[75,90]
    assert [e["chosen_delay_seconds"] for e in events]==[75,120]
    assert "private prompt" not in json.dumps(events)

def test_excessive_quota_delay_remains_bounded(tmp_path,monkeypatch):
    client,calls=fake_client(tmp_path,monkeypatch,[RateError(7200)])
    client.retry_wait=600;client.rate_floor=60
    waits=[];monkeypatch.setattr(g.time,"sleep",waits.append)
    with pytest.raises(RuntimeError,match="GEMINI_RATE_LIMIT_DEFERRED"):client.ask("x")
    assert not waits and len(calls)==1
    event=json.loads((client.cache.root/"rate_events.jsonl").read_text())
    assert event["retry_after_seconds"]==7200 and event["chosen_delay_seconds"] is None
