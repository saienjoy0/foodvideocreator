import pytest
from PIL import Image
from foodvideocreator import v11_background_handoff as h
from foodvideocreator.db import init_db,create_project,set_state
from foodvideocreator.assets import import_asset

def test_external_background_is_bound_to_master_and_never_approves(tmp_path,monkeypatch):
    con=init_db(tmp_path/"job.db")
    create_project(con,"x",None)
    src=tmp_path/"video.mp4";src.write_bytes(b"synthetic")
    bg=tmp_path/"generated.png";Image.new("RGB",(540,960),"red").save(bg)
    monkeypatch.delenv("FVC_REQUIRE_PREPROCESS",raising=False)
    import_asset(con,project_id="x",role="MAIN_SOURCE",path=src)
    with pytest.raises(RuntimeError,match="ONLY_AT_BLOCKED_BG"):
        h.register_background(con,"x",bg,tmp_path/"private")
    set_state(con,"x","THUMBNAIL_BG","BLOCKED");con.commit()
    art=h.register_background(con,"x",bg,tmp_path/"private")
    assert art["metadata"]["independent_qa_required"]
    assert con.execute("select count(*) from gates").fetchone()[0]==0
    out=tmp_path/"background.jpg"
    assert h.use_background(con,"x",out)["generation_provider"]=="external_ai_handoff"
    assert Image.open(out).size==(1080,1920)
    with open(art["path"],"ab") as f:f.write(b"changed")
    with pytest.raises(RuntimeError,match="CHANGED"):h.use_background(con,"x",out)
