import hashlib
import json
import os
from pathlib import Path
import pytest
from foodvideocreator import v11_chat_route as route

def setup_chat(tmp_path,monkeypatch):
    monkeypatch.setenv("FVC_CHAT_LOCAL_FIRST","1")
    monkeypatch.setenv("FVC_CHAT_NATIVE_SPOOL",str(tmp_path/"native"))
    monkeypatch.setenv("FVC_GEMINI_REMOTE_SPOOL",str(tmp_path/"gemini"))
    monkeypatch.delenv("FVC_GEMINI_CHECKPOINT",raising=False)
    monkeypatch.delenv("FVC_GEMINI_REMOTE_GH",raising=False)
    monkeypatch.delenv("FVC_ANALYZE_MODEL",raising=False)
    monkeypatch.delenv("FVC_INSPECT_MODEL",raising=False)

def test_native_handoff_identity_and_no_network(tmp_path,monkeypatch):
    setup_chat(tmp_path,monkeypatch)
    from foodvideocreator.v11_gemini import GeminiJSON
    with pytest.raises(RuntimeError,match="V11_CHAT_NATIVE_PENDING:"):
        GeminiJSON("gemini-2.5-flash").ask("editorial request")
    req=next((tmp_path/"native").glob("*/request.json"))
    identity=hashlib.sha256(req.read_bytes()).hexdigest()
    assert req.parent.name==identity
    envelope={"version":1,"request_sha256":identity,"operation":"editorial_text","provider":"chatgpt","response":{"test":"fixture"}}
    (req.parent/"response.json").write_text(json.dumps(envelope))
    assert GeminiJSON("gemini-2.5-flash").ask("editorial request")=={"test":"fixture"}
    envelope["request_sha256"]="0"*64
    (req.parent/"response.json").write_text(json.dumps(envelope))
    with pytest.raises(RuntimeError,match="CHAT_NATIVE_RESPONSE_IDENTITY"):
        GeminiJSON("gemini-2.5-flash").ask("editorial request")

def test_media_and_independent_review_not_native(tmp_path,monkeypatch):
    setup_chat(tmp_path,monkeypatch)
    from foodvideocreator.v11_gemini import GeminiJSON
    for model,parts in [("gemini-3-flash-preview",[]),("gemini-2.5-flash",[(b"test","image/jpeg")])]:
        with pytest.raises(RuntimeError,match="V11_REMOTE_GEMINI_PENDING:"):
            GeminiJSON(model).ask("review",parts)
    assert not (tmp_path/"native").exists()
    assert len(list((tmp_path/"gemini").glob("*/request.json")))==2

def test_research_without_evidence_blocks(tmp_path,monkeypatch):
    setup_chat(tmp_path,monkeypatch)
    with pytest.raises(RuntimeError,match="V11_CHAT_NATIVE_PENDING"):
        route.native_ask("research",research=True)
    req=next((tmp_path/"native").glob("*/request.json"))
    (req.parent/"response.json").write_text(json.dumps({"version":1,"request_sha256":req.parent.name,"operation":"web_research","provider":"chatgpt_web","response":{"claims":[],"ranking":[]}}))
    with pytest.raises(RuntimeError,match="CHAT_NATIVE_RESEARCH_EVIDENCE_MISSING"):
        route.native_ask("research",research=True)

def test_remote_preflight_is_explicit_and_not_actual_api_pass(tmp_path,monkeypatch):
    setup_chat(tmp_path,monkeypatch)
    monkeypatch.delenv("GEMINI_API_KEY",raising=False)
    monkeypatch.setenv("FVC_MEDIA_EDIT_AUTHORIZED","1")
    from foodvideocreator.v11_preflight import check
    strict=check()
    assert "GEMINI_API_KEY_REQUIRED" in strict["blockers"]
    routed=check(allow_remote_spool=True)
    assert "GEMINI_API_KEY_REQUIRED" not in routed["blockers"]
    assert routed["remote_spool"] and not routed["actual_api_call_verified"]

def test_voice_only_requests_missing_and_locks_request(tmp_path):
    voice=route.ConnectorVoiceProvider()
    req={"profile":{"voice_name":"Puck","style":"Japanese"},"lines":[{"id":"a001","text":"試験"}]}
    with pytest.raises(RuntimeError,match="V11_CONNECTOR_VOICE_PENDING:"):
        voice.synthesize_batch(req,tmp_path)
    assert json.loads((tmp_path/"missing_request.json").read_text())==req
    req["lines"][0]["text"]="変更"
    with pytest.raises(RuntimeError,match="LOCKED_VOICE_REQUEST_CHANGED"):
        voice.synthesize_batch(req,tmp_path)

def test_final_local_inspector_not_full_video_spool(tmp_path,monkeypatch):
    setup_chat(tmp_path,monkeypatch)
    from foodvideocreator import v11_admission as adm
    monkeypatch.setenv("FVC_REQUIRE_PREPROCESS","1")
    monkeypatch.setenv("FVC_FINAL_INSPECT","test-independent-inspector")
    f=tmp_path/"final.mp4";f.write_bytes(b"fixture")
    monkeypatch.setattr(adm,"probe",lambda p:{"frames":1,"duration":1})
    called=[]
    def call(cmd,payload,timeout):
        called.append(payload)
        # Deliberately incomplete: route must not turn this into PASS.
        return {"sha256":payload["sha256"],"master_sha256":"master","approved_video_sha256":"body","approved_thumbnail_sha256":"thumb"}
    monkeypatch.setattr(adm,"call",call)
    with pytest.raises(RuntimeError,match="FINAL_INSPECTION_COVERAGE_MISSING"):
        adm.require_final(f,{"master_sha256":"master","analysis":{}},approved_video_sha="body",approved_thumbnail_sha="thumb")
    assert len(called)==1
    assert not (tmp_path/"gemini").exists()

def test_pending_media_is_deferred_not_quality_fail():
    from foodvideocreator.preprocess_gate import is_deferred
    assert is_deferred("V11_REMOTE_GEMINI_PENDING:"+"a"*64)
    assert not is_deferred("V11_REMOTE_GEMINI_PENDING:invalid")
    assert not is_deferred("SOURCE_FRAME_UNCERTAIN")
