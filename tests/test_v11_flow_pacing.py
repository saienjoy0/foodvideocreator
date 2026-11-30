from foodvideocreator.v11_pacing import pacing_result
from foodvideocreator.v11_flow import drive, apply_contract, internal_accept
from foodvideocreator.db import init_db, create_project
from foodvideocreator.artifacts import write_json_artifact
from foodvideocreator.directives import set_directive
import pytest

def test_no_minimum_and_preserve_silent_window():
    attn=[{"segment_id":"a","start_sec":0,"end_sec":10,"mode":"NARRATION_REQUIRED"},
          {"segment_id":"b","start_sec":10,"end_sec":20,"mode":"ASMR_ONLY"}]
    seg=[{"segment_id":"a","text":"豆腐だ。"},{"segment_id":"b","text":""}]
    assert pacing_result(attn,seg,{},"豆腐だ。")["result"]=="PASS"
    seg[0]["text"]="長い説明文"*30
    assert pacing_result(attn,seg,{},seg[0]["text"])["result"]=="FAIL"
    seg[0]["text"]="豆腐だ。"; seg[1]["text"]="音"
    assert "SILENT_WINDOW:b" in pacing_result(attn,seg,{},"豆腐だ。")["errors"]

def test_internal_qa_not_user_approval(tmp_path):
    class App: pass
    app=App(); app.con=init_db(tmp_path/"job.db"); app.project_id="p"; create_project(app.con,"p")
    write_json_artifact(app.con,project_id="p",artifact_type="ANALYSIS",data={"ok":1},artifact_root=tmp_path,slot="ANALYSIS",filename="analysis.json")
    app._blocking_check_failures=lambda step:["CHECK"]
    with pytest.raises(RuntimeError,match="QA_FAILED"): internal_accept(app,"VIDEO_ANALYSIS","ANALYSIS")
    app._blocking_check_failures=lambda step:[]
    internal_accept(app,"VIDEO_ANALYSIS","ANALYSIS")
    row=app.con.execute("SELECT current_candidate_id,current_approved_id FROM artifact_slots WHERE project_id='p'").fetchone()
    assert row[0]==row[1]
    assert app.con.execute("SELECT count(*) FROM gates").fetchone()[0]==0
    assert app.con.execute("SELECT count(*) FROM events WHERE event_type='INTERNAL_QA_ACCEPTED'").fetchone()[0]==1

def test_normal_flow_two_gates_and_publishing_last(tmp_path):
    class Engine:
        def __init__(self):
            from foodvideocreator.contract import load_contract
            self.contract=load_contract("workflow/workflow_contract.yaml")
        def step(self,s): return self.contract["steps"][s]
    class App:
        def execute(self,s,**kw):
            self.seen.append(s)
            if s=="ROUTE_SELECTION":
                assert kw["route"]=="A"; set_directive(self.con,self.project_id,"ROUTE","A")
            if s=="CTA": assert kw["cta_none"] is True
            if s=="THUMBNAIL_BG": assert kw["force_mode"]=="B"
            return {"step":s,"gate":{"id":s} if s in ("SCRIPT_FINAL","THUMBNAIL_TEXT") else None}
        def _resolve_audio_policy_if_possible(self):
            set_directive(self.con,self.project_id,"BGM_POLICY","NONE"); return "V11_KEEP_AND_NARRATE"
    app=App(); app.con=init_db(tmp_path/"job.db"); app.project_id="p"; create_project(app.con,"p"); app.seen=[]; app.engine=Engine()
    apply_contract(app.engine)
    set_directive(app.con,"p","RANK_SELECTION",[1])
    assert drive(app,"VIDEO_ANALYSIS")["step"]=="SCRIPT_FINAL"
    assert drive(app,"PRODUCTION")["step"]=="THUMBNAIL_TEXT"
    assert drive(app,"FINAL")["status"]=="COMPLETE"
    assert app.seen==["VIDEO_ANALYSIS","RESEARCH_RANKING","SELECTION_CONFIRM","SCRIPT_DRAFT","TIPS","ROUTE_SELECTION","CTA","SCRIPT_FINAL","PRODUCTION","THUMBNAIL_BG","THUMBNAIL_TEXT","FINAL","PUBLISHING_A"]
