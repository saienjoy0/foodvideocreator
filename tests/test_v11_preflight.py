from foodvideocreator import v11_preflight as p

def test_reports_all_blockers_without_secret(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY",raising=False)
    monkeypatch.delenv("FVC_MEDIA_EDIT_AUTHORIZED",raising=False)
    def missing(name): raise p.importlib.metadata.PackageNotFoundError(name)
    monkeypatch.setattr(p.importlib.metadata,"version",missing)
    monkeypatch.setattr(p.shutil,"which",lambda name: "/bin/"+name)
    r=p.check()
    assert r["status"]=="BLOCKED"
    assert set(r["blockers"])=={"AUTHORIZED_MEDIA_REQUIRED","GEMINI_SDK_2_25_0_REQUIRED","GEMINI_API_KEY_REQUIRED"}
    monkeypatch.setenv("GEMINI_API_KEY","dummy-not-for-logging")
    monkeypatch.setenv("FVC_MEDIA_EDIT_AUTHORIZED","1")
    monkeypatch.setattr(p.importlib.metadata,"version",lambda name:"2.25.0")
    r=p.check()
    assert r["status"]=="PREREQUISITES_PRESENT"
    assert not r["actual_api_call_verified"]
    assert "dummy-not-for-logging" not in str(r)
