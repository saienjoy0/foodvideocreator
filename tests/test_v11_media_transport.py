import json
from pathlib import Path
import pytest
from foodvideocreator.v11_ephemeral_voice import init
from foodvideocreator import v11_media_transport as t
from foodvideocreator import v11_media_client as c

def test_media_transport_exact_run_and_chunks(tmp_path,monkeypatch):
    job="b"*32;head="c"*40
    monkeypatch.setenv("GITHUB_RUN_ID","123")
    monkeypatch.setenv("GITHUB_SHA",head)
    s=init(job,tmp_path/"runner")
    p=tmp_path/"test.mp4";p.write_bytes(b"synthetic media"*30)
    with pytest.raises(RuntimeError,match="AUTHORIZED"):c.prepare([p],s,job,123,head,tmp_path/"no")
    local=tmp_path/"client"
    out=c.prepare([p],s,job,123,head,local,authorized=True)
    assert out["chunks"]==1
    import base64
    header=json.loads((local/"header.json").read_text())
    chunks=[base64.b64decode((local/"part_0000.b64").read_bytes())]
    with pytest.raises(ValueError,match="IDENTITY"):t.open_input(header,chunks,(tmp_path/"runner/private.pem").read_bytes(),job,124,head)
    with pytest.raises(ValueError,match="HASH"):t.open_input(header,[b"x"+chunks[0][1:]],(tmp_path/"runner/private.pem").read_bytes(),job,123,head)
    raw,key=t.open_input(header,chunks,(tmp_path/"runner/private.pem").read_bytes(),job,123,head)
    manifest=t.unpack(raw,tmp_path/"input",t.INPUT_MAX)
    assert (tmp_path/"input/source_000.mp4").read_bytes()==p.read_bytes()
    assert manifest["metadata"]["authorized"] is True
    report=tmp_path/"state.json"
    report.write_text(json.dumps({"status":"BLOCKED","sources":[{"path":"input/source_000.mp4","sha256":t.digest(p.read_bytes())}],"attempts":[]}))
    result=t.pack({"state.json":report},{"operation":"stage00","status":"BLOCKED","input_files":manifest["files"]},t.OUTPUT_MAX)
    encrypted=tmp_path/"result.enc";encrypted.write_bytes(t.seal_output(result,job,key))
    restored=c.restore(encrypted,local)
    assert restored["status"]=="BLOCKED" and restored["master"] is None
    assert json.loads(Path(restored["state_path"]).read_text())["sources"][0]["path"]==str(p)
    with pytest.raises(ValueError,match="UNSAFE_NAME"):t.pack({"../bad.mp4":p},{},t.INPUT_MAX)
    with pytest.raises(ValueError,match="TOO_LARGE"):t.pack({"x.mp4":p},{},10)

def test_media_output_authentication(tmp_path):
    from cryptography.exceptions import InvalidTag
    key=b"k"*32;job="a"*32
    result=t.seal_output(b"test",job,key)
    assert t.open_output(result,job,key)==b"test"
    with pytest.raises(InvalidTag):t.open_output(result,"b"*32,key)
    with pytest.raises(InvalidTag):t.open_output(result,job,b"x"*32)
