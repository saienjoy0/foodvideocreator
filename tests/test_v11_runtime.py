import json
import subprocess
import pytest
from foodvideocreator import v11_runtime as r

def test_private_runtime_does_not_overwrite_source(tmp_path,monkeypatch):
    root=tmp_path/"private"; checkout=tmp_path/"repo";assets=tmp_path/"assets"
    (checkout/"workflow").mkdir(parents=True);(checkout/"workflow/workflow_contract.yaml").write_text("{}")
    (checkout/"rules/v4").mkdir(parents=True);assets.mkdir()
    r.private_root(root);(root/"runner-public.pem").write_text("test")
    monkeypatch.setenv("GEMINI_API_KEY","synthetic")
    src=tmp_path/"video.mp4";src.write_bytes(b"example")
    calls=[]
    def call(args,checkout,env):
        calls.append(args); assert env["FVC_REQUIRE_PREPROCESS"]=="1"
        if args[-1]=="init":(root/"jobs/job/job.db").touch()
        return {"status":"test"}
    monkeypatch.setattr(r,"run_cli",call)
    with pytest.raises(RuntimeError,match="AUTHORIZED"):r.submit(root,"job",assets,checkout,[src])
    assert r.submit(root,"job",assets,checkout,[src],authorized=True)=={"status":"test"}
    assert len(calls)==2
    assert r.submit(root,"job",assets,checkout,[src],authorized=True)=={"status":"test"}
    assert len(calls)==3
    src.write_bytes(b"modified")
    with pytest.raises(RuntimeError,match="JOB_SOURCE_CHANGED"):
        r.submit(root,"job",assets,checkout,[src],authorized=True)
    assert (root/"jobs/job/inputs/000.mp4").read_bytes()==b"example"

def test_private_root_refuses_git_checkout(tmp_path):
    (tmp_path/".git").mkdir()
    with pytest.raises(RuntimeError,match="OUTSIDE_GIT"):
        r.private_root(tmp_path/"private")
