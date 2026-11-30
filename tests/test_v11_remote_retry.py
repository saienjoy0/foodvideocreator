import json
import pytest
from foodvideocreator.v11_remote_gemini import recover_deferred
from foodvideocreator.preprocess_gate import is_deferred

ID="a"*64

def session(root):
    s=root/"session"; p=s/"download_result"/"result.enc"
    p.parent.mkdir(parents=True); p.write_bytes(b"synthetic fixture")
    return s,p

def test_rate_limit_delay_is_persisted_and_exact_session_archived(tmp_path):
    s,p=session(tmp_path);report={"error":"GEMINI_RATE_LIMIT_DEFERRED"}
    with pytest.raises(RuntimeError,match="V11_REMOTE_GEMINI_RETRY_DEFERRED"):
        recover_deferred(tmp_path,ID,s,p,report,now=100)
    assert json.loads((s/"retry.json").read_text())["not_before"]==400
    with pytest.raises(RuntimeError,match="V11_REMOTE_GEMINI_RETRY_DEFERRED"):
        recover_deferred(tmp_path,ID,s,p,report,now=399)
    assert p.is_file()
    with pytest.raises(RuntimeError,match="V11_REMOTE_GEMINI_PENDING"):
        recover_deferred(tmp_path,ID,s,p,report,now=400)
    assert not s.exists()
    assert (tmp_path/"failed_sessions/0001/download_result/result.enc").read_bytes()==b"synthetic fixture"

def test_transient_retries_are_bounded_and_permanent_failures_rejected(tmp_path):
    report={"error":"GEMINI_SERVICE_DEFERRED"}
    for n in range(2):
        s,p=session(tmp_path)
        with pytest.raises(RuntimeError,match="V11_REMOTE_GEMINI_RETRY_DEFERRED"):
            recover_deferred(tmp_path,ID,s,p,report,now=1000+n*100)
        with pytest.raises(RuntimeError,match="V11_REMOTE_GEMINI_PENDING"):
            recover_deferred(tmp_path,ID,s,p,report,now=1060+n*100)
    s,p=session(tmp_path)
    with pytest.raises(RuntimeError,match="REMOTE_GEMINI_RETRY_BUDGET_EXHAUSTED"):
        recover_deferred(tmp_path,ID,s,p,report,now=1300)
    with pytest.raises(RuntimeError,match="REMOTE_GEMINI_CALL_BLOCKED"):
        recover_deferred(tmp_path,ID,s,p,{"error":"GEMINI_PERMISSION_DENIED"},now=1300)
    assert p.is_file()

def test_deferred_code_does_not_consume_repair_budget():
    assert is_deferred("V11_REMOTE_GEMINI_RETRY_DEFERRED:"+ID)
    assert not is_deferred("V11_REMOTE_GEMINI_RETRY_DEFERRED:invalid")
    assert not is_deferred("REMOTE_GEMINI_RETRY_BUDGET_EXHAUSTED")
