import json
from pathlib import Path

from foodvideocreator import preprocess_gate as g


def report(digest, n):
    return {"sha256": digest, "coverage": {k:list(range(n)) for k in g.DETECTORS},
            "checks": {k:"PASS" for k in g.CHECKS}, "findings":[]}


def test_missing_coverage_and_wrong_sha():
    r=report("a", 3)
    r["coverage"]["logo"]=[0,0,2]
    r["checks"]["account_id"]="FAIL"
    assert set(g.semantic_errors(r,"b",3)) == {"wrong_file_sha","coverage:logo","check:account_id"}


def test_missing_adapter_blocks(tmp_path):
    src=tmp_path/"src.mp4"
    src.write_bytes(b"source")
    assert g.run_job([src],tmp_path/"job",None,None,None)["status"]=="BLOCKED"


def test_repair_until_pass_and_master_integrity(tmp_path,monkeypatch):
    src=tmp_path/"src.mp4"
    src.write_bytes(b"source")
    inspections=[]
    def fake_call(cmd,payload,timeout):
        if cmd=="analyze":
            return {"source_sha256":[g.sha(src)],"audio_expected":True,
                    "screen_text":[],"speech":[],"transcript_status":"PASS","timeline":[{}]}
        if cmd=="render":
            Path(payload["output"]).write_bytes(str(payload["attempt"]).encode())
            if payload["attempt"]>1:
                assert "check:platform_logo" in payload["history"][-1]["errors"]
            return {}
        inspections.append(payload["sha256"])
        r=report(payload["sha256"],3)
        if len(inspections)==1:
            r["checks"]["platform_logo"]="FAIL"
        return r
    monkeypatch.setattr(g,"call",fake_call)
    monkeypatch.setattr(g,"mechanical",lambda p,a:({"frames":3},[]))
    state=g.run_job([src],tmp_path/"job","analyze","render","inspect",attempts=1)
    assert state["status"]=="BLOCKED"
    state=g.run_job([src],tmp_path/"job","analyze","render","inspect",attempts=1)
    assert state["status"]=="PASS"
    assert len(state["attempts"])==2
    Path(state["master"]).write_bytes(b"tampered")
    assert g.run_job([src],tmp_path/"job","analyze","render","inspect")["status"]=="BLOCKED"


def test_real_ffmpeg_machine_gate(tmp_path):
    import shutil, subprocess
    import pytest
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg not available")
    f=tmp_path/"valid.mp4"
    subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","color=c=red:s=1080x1920:r=5",
                    "-t","0.4","-c:v","libx264","-pix_fmt","yuv420p",str(f)],check=True)
    info,errors=g.mechanical(f,False)
    assert info["frames"]==2 and errors==[]
    assert "audio" in g.mechanical(f,True)[1]


def test_transcript_failure_reanalyzes_before_next_render(tmp_path,monkeypatch):
    src=tmp_path/"source.mp4";src.write_bytes(b"source")
    calls=[]
    def fake_call(cmd,payload,timeout):
        if cmd=="analyze":
            revision=1 if "previous_analysis" in payload else 0
            if revision:assert payload["repair_reason"]=="transcript_complete"
            calls.append(("analyze",revision))
            return {"source_sha256":[g.sha(src)],"audio_expected":False,"screen_text":[],"speech":[{"revision":revision}],"transcript_status":"PASS","timeline":[{}]}
        if cmd=="render":
            calls.append(("render",payload["analysis"]["speech"][0]["revision"]))
            Path(payload["output"]).write_bytes(str(payload["attempt"]).encode());return {}
        result=report(payload["sha256"],1)
        if not payload["analysis"]["speech"][0]["revision"]:result["checks"]["transcript_complete"]="FAIL"
        return result
    monkeypatch.setattr(g,"call",fake_call)
    monkeypatch.setattr(g,"mechanical",lambda p,a:({"frames":1},[]))
    state=g.run_job([src],tmp_path/"job","analyze","render","inspect",attempts=2)
    assert state["status"]=="PASS" and calls==[("analyze",0),("render",0),("analyze",1),("render",1)]
    assert len(state["transcript_reanalysis"])==1
