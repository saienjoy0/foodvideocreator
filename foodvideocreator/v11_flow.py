"""v11 orchestration; internal QA is not user approval."""
from __future__ import annotations
import json
from pathlib import Path
from .artifacts import get_candidate, get_approved, artifact_is_fresh
from .db import emit_event, set_state, bump_workflow_revision, get_workflow_revision
from .directives import get_directive, set_directive

INTERNAL = {"VIDEO_ANALYSIS","SELECTION_CONFIRM","SCRIPT_DRAFT","CTA","PRODUCTION","THUMBNAIL_BG","PUBLISHING_A","PUBLISHING_B"}
USER = {"SCRIPT_FINAL","THUMBNAIL_TEXT","BASE_COPY","BASE_IMAGES"}
BGM_CHOICES = {"FIXED","HOW_TO_COOK","WAKUWAKU"}

def internal_accept(app, step, slot):
    art=get_candidate(app.con,app.project_id,slot)
    if not art or not artifact_is_fresh(app.con,art["artifact_id"]):
        raise RuntimeError("V11_INTERNAL_ARTIFACT_INVALID")
    if app._blocking_check_failures(step):
        raise RuntimeError("V11_INTERNAL_QA_FAILED")
    app.con.execute("UPDATE artifact_slots SET current_approved_id=?,change_pending=0 WHERE project_id=? AND slot=? AND current_candidate_id=?",
                    (art["artifact_id"],app.project_id,slot,art["artifact_id"]))
    bump_workflow_revision(app.con,app.project_id,get_workflow_revision(app.con,app.project_id))
    emit_event(app.con,app.project_id,"INTERNAL_QA_ACCEPTED",{"step":step,"artifact_id":art["artifact_id"],"sha256":art["sha256"]})
    app.con.commit()

def next_step(app, step):
    route=get_directive(app.con,app.project_id,"ROUTE","A")
    if step=="PRODUCTION": return "BASE_COPY" if route=="B" else "THUMBNAIL_BG"
    if step=="FINAL": return "PUBLISHING_B" if route=="B" else "PUBLISHING_A"
    if step in {"PUBLISHING_A","PUBLISHING_B"}: return "END"
    return app.engine.step(step)["next_step"]

def apply_contract(engine):
    steps=engine.contract["steps"]
    for p in ("PUBLISHING_A","PUBLISHING_B"):
        steps[p]["data_dependencies"].append("FINAL_VIDEO")
    steps["BASE_COPY"]["data_dependencies"]=["SCRIPT_FINAL"]
    steps["BASE_COPY"]["control_requirements"]=["SCRIPT_FINAL_APPROVED","VIDEO_APPROVED"]
    steps["THUMBNAIL_BG"]["control_requirements"]=["VIDEO_APPROVED","BASE_IMAGES_APPROVED_IF_ROUTE_B"]

def selected_ranks(app):
    current=get_directive(app.con,app.project_id,"RANK_SELECTION")
    if current: return current
    rank=get_candidate(app.con,app.project_id,"RANKING")
    if not rank: raise RuntimeError("V11_RANKING_REQUIRED")
    data=json.loads(Path(rank["path"]).read_text(encoding="utf-8"))["ranking"]
    # Choose the strongest evidence-backed ranked story. Optional context is
    # already added by the selection activity, not by fabricating claims.
    candidates=sorted(int(x["rank"]) for x in data if x.get("claim_id") and int(x["rank"])>0)
    if not candidates: raise RuntimeError("V11_NO_ELIGIBLE_RANK")
    return candidates[:1]

def drive(app, start, **kwargs):
    """Run until a real human gate, missing dependency, QA failure or completion.
    Never mark an unverified candidate as approved and never rerun an open gate.
    """
    from .workflow import WorkflowBlocked
    results=[]; retries={}
    if app.con.execute("SELECT 1 FROM gates WHERE project_id=? AND status='OPEN'",(app.project_id,)).fetchone():
        return {"status":"WAITING_APPROVAL","results":results}
    step=start
    for _ in range(24):
        if step in (None,"END"):
            return {"status":"COMPLETE","results":results}
        args=dict(kwargs)
        if step=="SELECTION_CONFIRM": args["ranks"]=selected_ranks(app)
        if step=="ROUTE_SELECTION": args["route"]=get_directive(app.con,app.project_id,"ROUTE","A")
        if step=="CTA": args["cta_none"]=get_directive(app.con,app.project_id,"ROUTE","A")=="A" and not get_directive(app.con,app.project_id,"CTA_REQUESTED",False)
        if step=="THUMBNAIL_BG": args["force_mode"]="B"
        if step=="PRODUCTION":
            policy=app._resolve_audio_policy_if_possible()
            if not policy: return {"status":"MAIN_SOURCE_REQUIRED","results":results}
            if policy=="V11_REMOVE_AND_NARRATE" and get_directive(app.con,app.project_id,"BGM_POLICY") not in BGM_CHOICES:
                return {"status":"WAITING_BGM","prompt":"②fixed_bgm ③How_to_Cook ④わくわくクッキングタイム的なBGM","results":results}
        try:
            item=app.execute(step,**args)
        except (RuntimeError,ValueError,OSError) as exc:
            if step=="THUMBNAIL_TEXT" and "copy_lines" not in args and str(exc).startswith("V11_THUMBNAIL_") and retries.get(step,0)<2:
                retries[step]=retries.get(step,0)+1;continue
            set_state(app.con,app.project_id,step,"BLOCKED"); app.con.commit()
            return {"status":"BLOCKED","step":step,"reason":str(exc),"results":results}
        results.append(item)
        gate=item.get("gate")
        if item.get("blocked_checks") or (gate and gate.get("blocked_checks")):
            if step in {"THUMBNAIL_BG","THUMBNAIL_TEXT"} and "copy_lines" not in args and retries.get(step,0)<2:
                retries[step]=retries.get(step,0)+1;continue
            return {"status":"BLOCKED","step":step,"results":results}
        if gate:
            return {"status":"WAITING_APPROVAL","step":step,"gate":gate,"results":results}
        step=next_step(app,step)
    return {"status":"BLOCKED","reason":"V11_STEP_LIMIT","results":results}
