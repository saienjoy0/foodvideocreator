import json
import pytest
from foodvideocreator import v11_admission as v
from foodvideocreator import preprocess_gate as g

def test_missing_and_tampered_master(tmp_path, monkeypatch):
    monkeypatch.setenv("FVC_REQUIRE_PREPROCESS","1")
    src=tmp_path/"source"; src.write_bytes(b"source")
    p=tmp_path/"master.mp4"; p.write_bytes(b"master")
    with pytest.raises(RuntimeError,match="PREPROCESS_ADMISSION_BLOCKED"):
        v.require_master(p,{})
    digest=g.sha(p)
    report={"sha256":digest,"coverage":{k:[0,1] for k in g.DETECTORS},
            "checks":{k:"PASS" for k in g.CHECKS},"findings":[]}
    state={"status":"PASS","master":str(p),"master_sha256":digest,
           "sources":[{"path":str(src),"sha256":g.sha(src)}],
           "attempts":[{"status":"PASS","errors":[],"candidate":str(p),"sha256":digest,"inspection":report}]}
    f=tmp_path/"state.json"; f.write_text(json.dumps(state))
    meta={"preprocess_status":"PASS","preprocess_sha256":digest,"preprocess_state":str(f)}
    monkeypatch.setattr(v,"probe",lambda p:{"frames":2})
    assert v.require_master(p,meta)["status"]=="PASS"
    report["coverage"]["ocr"]=[0]; f.write_text(json.dumps(state))
    with pytest.raises(RuntimeError,match="semantic evidence incomplete"):
        v.require_master(p,meta)
    report["coverage"]["ocr"]=[0,1]; f.write_text(json.dumps(state))
    p.write_bytes(b"tampered")
    with pytest.raises(RuntimeError,match="stale"):
        v.require_master(p,meta)

def test_final_requires_independent_inspector(tmp_path,monkeypatch):
    monkeypatch.setenv("FVC_REQUIRE_PREPROCESS","1")
    monkeypatch.delenv("FVC_FINAL_INSPECT",raising=False)
    with pytest.raises(RuntimeError,match="FINAL_INDEPENDENT_INSPECTOR_REQUIRED"):
        v.require_final(tmp_path/"none",{},approved_video_sha="v",approved_thumbnail_sha="t")

def test_legacy_mode_unchanged(monkeypatch):
    monkeypatch.delenv("FVC_REQUIRE_PREPROCESS",raising=False)
    assert v.require_master("unused",{}) is None
    assert v.require_final("unused",{},approved_video_sha="v",approved_thumbnail_sha="t") is None
