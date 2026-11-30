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


def test_connector_handoff_contains_ciphertext_only(tmp_path,monkeypatch):
    import hashlib
    job="e"*32;head="f"*40
    monkeypatch.setenv("GITHUB_RUN_ID","456")
    monkeypatch.setenv("GITHUB_SHA",head)
    sess=init(job,tmp_path/"runner")
    src=tmp_path/"source.mp4";src.write_bytes(b"synthetic"*100)
    root=tmp_path/"client"
    c.prepare([src],sess,job,456,head,root,authorized=True)
    with pytest.raises(RuntimeError,match="PUBLIC_CIPHERTEXT_TRANSFER_CONSENT_REQUIRED"):c.connector_handoff(root)
    manifest=c.connector_handoff(root,allow_public_ciphertext=True)
    assert {x["name"] for x in manifest["files"]}=={"part_0000.b64","header.json"}
    for row in manifest["files"]:
        raw=Path(row["path"]).read_bytes()
        if row["format"]=="base64_lines":raw=b"".join(raw.splitlines())
        assert len(raw)==row["bytes"]
        assert hashlib.sha1(b"blob "+str(len(raw)).encode()+b"\0"+raw).hexdigest()==row["git_blob_sha"]
    assert sorted(x.name for x in (root/"handoff").iterdir())==["header.txt","index.json","part_0000.b64.txt"]

def test_adapter_failure_code_is_preserved_without_private_stderr(tmp_path,monkeypatch):
    import subprocess
    from foodvideocreator import preprocess_gate as gate
    p=tmp_path/"source.mp4";p.write_bytes(b"source")
    def fail(*args,**kw):raise subprocess.CalledProcessError(2,"adapter",stderr="private text\nV11_ADAPTER_BLOCKED:RuntimeError:SOURCE_FRAME_UNCERTAIN\n")
    monkeypatch.setattr(gate.subprocess,"run",fail)
    state=gate.run_job([p],tmp_path/"work","analyze","render","inspect")
    assert state["status"]=="BLOCKED" and state["reason"]=="SOURCE_FRAME_UNCERTAIN"
    assert "private text" not in json.dumps(state)
