import pytest
from foodvideocreator import v11_desktop as d
from foodvideocreator.db import init_db,create_project,set_state
from foodvideocreator.artifacts import write_json_artifact

def test_desktop_approval_requires_displayed_exact_gate(tmp_path,monkeypatch):
    job="job";root=tmp_path/"private";path=d.job_paths(root,job);con=init_db(path/"job.db")
    create_project(con,job,None)
    art=write_json_artifact(con,project_id=job,artifact_type="SCRIPT_FINAL",data={"text":"テスト。"},artifact_root=path/"artifacts",slot="SCRIPT_FINAL")
    con.execute("INSERT INTO gates(gate_id,project_id,stage,artifact_id,artifact_sha256) VALUES(?,?,?,?,?)",("g1",job,"SCRIPT_FINAL_APPROVAL",art["artifact_id"],art["sha256"]))
    set_state(con,job,"SCRIPT_FINAL","WAITING_USER");con.commit()
    assert d.snapshot(root,job)["gate"]["gate_id"]=="g1"
    with pytest.raises(RuntimeError,match="DISPLAYED_GATE_CHANGED"):
        d.approve_displayed(root,job,"assets","checkout","g0",art["sha256"])
    calls=[]
    monkeypatch.setattr(d,"command",lambda *args,**kw:calls.append((args,kw)) or {"ok":True})
    assert d.approve_displayed(root,job,"assets","checkout","g1",art["sha256"])=={"ok":True}
    assert calls[0][1]=={"expected_gate_id":"g1","expected_artifact_sha":art["sha256"]}
    with open(art["path"],"ab") as f:f.write(b"tamper")
    with pytest.raises(RuntimeError,match="BYTES_CHANGED"):d.snapshot(root,job)
