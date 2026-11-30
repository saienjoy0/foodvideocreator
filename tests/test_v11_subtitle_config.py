from foodvideocreator.v11_config import subtitle_anchor_ratio
from foodvideocreator.subtitles import build_ass

def test_v11_moves_subtitle_up_15px(tmp_path,monkeypatch):
    cues=[{"start":0,"end":1,"text":"字幕の位置"}]
    monkeypatch.delenv("FVC_REQUIRE_PREPROCESS",raising=False)
    old=build_ass(cues,tmp_path/"old.ass",width=720,height=1280).read_text(encoding="utf-8-sig")
    monkeypatch.setenv("FVC_REQUIRE_PREPROCESS","1")
    new=build_ass(cues,tmp_path/"new.ass",width=720,height=1280).read_text(encoding="utf-8-sig")
    assert round(1280*subtitle_anchor_ratio())==1051
    def margin(s):
        return int(next(x for x in s.splitlines() if x.startswith("Style:")).split(",")[-2])
    assert margin(new)-margin(old)==15
