import base64,json,os,hashlib
from pathlib import Path
import pytest
from foodvideocreator import v11_media_upload_first as u
from foodvideocreator import v11_media_upload_worker as w
from foodvideocreator.v11_ephemeral_voice import init
from foodvideocreator.v11_media_transport import unpack
from foodvideocreator.v11_gemini_resilience import canonical

JOB="a"*32
HEAD="b"*40
def setup(tmp_path,size=400000):
    fixture=tmp_path/"fixture.bin";fixture.write_bytes(os.urandom(size))
    root=tmp_path/"client"
    u.prepare({"fixture.bin":fixture},{"operation":"transport_smoke","authorized":True},JOB,root)
    index=u.handoff(root,authorized=True)
    return fixture,root,index
def session(tmp_path,monkeypatch,attempt):
    monkeypatch.setenv("GITHUB_RUN_ID","123")
    monkeypatch.setenv("GITHUB_SHA",HEAD)
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT",str(attempt))
    p=tmp_path/f"runner{attempt}"
    return p,init(JOB,p)
def publish_fixture(root,index,checkout):
    prefix=checkout/"v11_media_v3"/JOB;prefix.mkdir(parents=True)
    for row in index["files"]:(prefix/row["name"]).write_bytes((root/row["name"]).read_bytes())
    marker=checkout/"v11_media_v3_ready"/(JOB+".json");marker.parent.mkdir()
    for row in index["files"]:u.Progress(root).record(row["name"],row["git_blob_sha"])
    marker.write_bytes(canonical(u.Progress(root).ready()))
    return marker

def test_real_size_resume_and_rewrap(tmp_path,monkeypatch):
    fixture,root,index=setup(tmp_path,6711139)
    assert len(index["files"])>30
    first=index["files"][0]
    p=u.Progress(root);p.record(first["name"],first["git_blob_sha"])
    with pytest.raises(RuntimeError,match="V3_INCOMPLETE_TRANSFER"):p.ready()
    # New instance after process restart; preserve first receipt.
    p=u.Progress(root);assert first not in p.pending()
    for row in p.pending():p.record(row["name"],row["git_blob_sha"])
    assert p.ready()["header_sha256"]==index["header_sha256"]
    assert u.prepare({"fixture.bin":fixture},{"operation":"transport_smoke","authorized":True},JOB,root)["reused"]
    assert u.handoff(root,authorized=True)==index
    assert (root/"request.key").stat().st_mode&0o777==0o600
    assert all(r["name"] not in ("request.key","client.json") for r in index["files"])
    h=u.verify_local(root);chunks=[base64.b64decode((root/f"part_{i:04d}.b64").read_bytes()) for i in range(len(h["chunks"]))]
    p1,s1=session(tmp_path,monkeypatch,1);e1=u.wrap_key(root,s1,"123",HEAD,1)
    p2,s2=session(tmp_path,monkeypatch,2);e2=u.wrap_key(root,s2,"123",HEAD,2)
    with pytest.raises(RuntimeError,match="V3_KEY_IDENTITY"):u.open_payload(h,chunks,e1,s2,(p2/"private.pem").read_bytes(),JOB,"123",HEAD,2)
    raw,key=u.open_payload(h,chunks,e2,s2,(p2/"private.pem").read_bytes(),JOB,"123",HEAD,2)
    m=unpack(raw,tmp_path/"unpacked",u.INPUT_MAX)
    assert m["files"]["fixture.bin"]["sha256"]==hashlib.sha256(fixture.read_bytes()).hexdigest()
    assert key==(root/"request.key").read_bytes()
    assert u.handoff(root,authorized=True)==index

def test_integrity_and_permission_fail_closed(tmp_path):
    fixture,root,index=setup(tmp_path)
    with pytest.raises(RuntimeError,match="PUBLIC_CIPHERTEXT"):u.handoff(root)
    with pytest.raises(RuntimeError,match="V3_REMOTE_BLOB_HASH"):u.Progress(root).record(index["files"][0]["name"],"0"*40)
    part=root/"part_0000.b64";raw=part.read_bytes();part.write_bytes(b"A"+raw[1:] if raw[:1]!=b"A" else b"B"+raw[1:])
    with pytest.raises(RuntimeError,match="V3_CHUNK_HASH"):u.verify_local(root)

def test_worker_rejects_incomplete_and_returns_authenticated_result(tmp_path,monkeypatch):
    fixture,root,index=setup(tmp_path)
    checkout=tmp_path/"checkout";marker=publish_fixture(root,index,checkout)
    p,s=session(tmp_path,monkeypatch,1)
    e=u.wrap_key(root,s,"123",HEAD,1)
    monkeypatch.setattr(w,"read_remote",lambda path:canonical(e))
    missing=checkout/"v11_media_v3"/JOB/"part_0000.b64";raw=missing.read_bytes();missing.unlink()
    with pytest.raises(FileNotFoundError):w.load(JOB,checkout,marker)
    missing.write_bytes(raw)
    assert w.run(JOB,p,checkout,marker,wait=1)==0
    assert not (p/"private.pem").exists()
    report=u.restore_smoke(p/"result.enc",root)
    assert report["status"]=="TRANSPORT_PASS" and report["size"]==fixture.stat().st_size
    assert report["sha256"]==hashlib.sha256(fixture.read_bytes()).hexdigest()
    bad=tmp_path/"bad.enc";raw=(p/"result.enc").read_bytes();bad.write_bytes(raw[:-1]+bytes([raw[-1]^1]))
    with pytest.raises(Exception):u.restore_smoke(bad,root)
    fixture.write_bytes(b"changed")
    with pytest.raises(RuntimeError,match="V3_SOURCE_CHANGED"):u.restore_smoke(p/"result.enc",root)

def test_publish_resume_missing_only(tmp_path,monkeypatch):
    from foodvideocreator import v11_actions_upload_first_bridge as b
    fixture,root,index=setup(tmp_path)
    blobs={};posts=[];calls=[];interrupt=[True]
    def api(path,method="GET",payload=None):
        calls.append((path,method))
        if "/contents/" in path:raise RuntimeError("not found")
        if "/git/blobs/" in path:
            key=path.rsplit("/",1)[1]
            if key not in blobs:raise RuntimeError("not found")
            return {"sha":key}
        if path.endswith("/git/blobs"):
            raw=base64.b64decode(payload["content"]);key=u.blob_sha(raw)
            if interrupt[0] and posts:raise KeyboardInterrupt()
            posts.append(key);blobs[key]=raw;return {"sha":key}
        if "/git/ref/heads/" in path:return {"object":{"sha":"parent"}}
        if "/git/commits/parent" in path:return {"tree":{"sha":"tree"}}
        if path.endswith("/git/trees"):return {"sha":"newtree"}
        if path.endswith("/git/commits"):return {"sha":"commit"}
        if "/git/refs/heads/" in path:return {}
        raise AssertionError(path)
    monkeypatch.setattr(b,"api",api)
    with pytest.raises(KeyboardInterrupt):b.publish(root)
    assert len(posts)==1
    assert len(u.Progress(root).state["verified"])==1
    assert not any("/git/refs/heads/" in p for p,m in calls)
    interrupt[0]=False
    assert b.publish(root)=="commit"
    assert posts.count(index["files"][0]["git_blob_sha"])==1
    assert not u.Progress(root).pending()
    assert sum("/git/refs/heads/" in p for p,m in calls)==1

def test_changed_input_cannot_reuse_ciphertext(tmp_path):
    fixture,root,index=setup(tmp_path)
    fixture.write_bytes(b"changed")
    with pytest.raises(RuntimeError,match="V3_SOURCE_CHANGED"):
        u.prepare({"fixture.bin":fixture},{"operation":"transport_smoke","authorized":True},JOB,root)
