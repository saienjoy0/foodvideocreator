import json
from pathlib import Path
import pytest
from foodvideocreator.v11_gemini import GeminiJSON
from foodvideocreator.v11_remote_gemini import make_request,request_id
from foodvideocreator.v11_ephemeral_voice import init
from foodvideocreator import v11_media_transport as t
from foodvideocreator import v11_media_client as c

def test_sdk_free_remote_spool_and_authenticated_replay(tmp_path,monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY",raising=False)
    monkeypatch.setenv("FVC_GEMINI_REMOTE_SPOOL",str(tmp_path/"spool"))
    monkeypatch.delenv("FVC_GEMINI_REMOTE_GH",raising=False)
    model="gemini-2.5-flash";prompt="Test synthetic request"
    g=GeminiJSON(model)
    part=g.part(b"synthetic image","image/jpeg")
    with pytest.raises(RuntimeError,match="V11_REMOTE_GEMINI_PENDING:"):g.ask(prompt,[part])
    folder,rid=make_request(model,prompt,[part],False,tmp_path/"spool")
    job="c"*32;head="d"*40
    monkeypatch.setenv("GITHUB_RUN_ID","123")
    monkeypatch.setenv("GITHUB_SHA",head)
    sess=init(job,tmp_path/"runner")
    local=folder/"session"
    c.prepare_rpc(folder/"request.json",sess,job,123,head,local,authorized=True)
    import base64
    h=json.loads((local/"header.json").read_text())
    chunks=[base64.b64decode((local/f"part_{i:04d}.b64").read_bytes()) for i in range(len(h["chunks"]))]
    raw,key=t.open_input(h,chunks,(tmp_path/"runner/private.pem").read_bytes(),job,123,head)
    m=t.unpack(raw,tmp_path/"input",t.INPUT_MAX)
    assert m["metadata"]["operation"]=="gemini_json"
    assert request_id(json.loads((tmp_path/"input/request.json").read_text()))==rid
    response=tmp_path/"response.json";response.write_text(json.dumps({"request_id":rid,"response":{"color":"red"}}))
    result=t.pack({"response.json":response},{"operation":"gemini_json","status":"PASS","input_files":m["files"]},t.OUTPUT_MAX)
    dest=local/"download_result";dest.mkdir()
    (dest/"result.enc").write_bytes(t.seal_output(result,job,key))
    assert g.ask(prompt,[part])=={"color":"red"}
    assert g.ask(prompt,[part])=={"color":"red"}
    (local/"result/response.json").write_text("{}")
    with pytest.raises(RuntimeError,match="RESTORED_FILE_CHANGED"):g.ask(prompt,[part])


def test_remote_final_pending_has_no_local_api_requirement(tmp_path,monkeypatch):
    from foodvideocreator import v11_admission as admission
    monkeypatch.setenv("FVC_REQUIRE_PREPROCESS","1")
    monkeypatch.setenv("FVC_GEMINI_REMOTE_SPOOL",str(tmp_path/"spool"))
    monkeypatch.delenv("FVC_FINAL_INSPECT",raising=False)
    monkeypatch.delenv("FVC_GEMINI_REMOTE_GH",raising=False)
    p=tmp_path/"final.mp4";p.write_bytes(b"synthetic")
    b=tmp_path/"body.mp4";b.write_bytes(b"body")
    tpath=tmp_path/"thumbnail.jpg";tpath.write_bytes(b"thumbnail")
    monkeypatch.setattr(admission,"probe",lambda x:{"frames":3,"duration":1.0})
    with pytest.raises(RuntimeError,match="V11_REMOTE_FINAL_QA_PENDING:"):
        admission.require_final(p,{"master_sha256":"m","analysis":{}},approved_video_sha="v",approved_thumbnail_sha="t",approved_video_path=b,approved_thumbnail_path=tpath,approved_text={})
    paths=list((tmp_path/"spool").glob("final_*/payload.json"))
    assert len(paths)==1 and json.loads(paths[0].read_text())["sha256"]==admission.sha(p)
