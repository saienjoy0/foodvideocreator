"""Regression tests for translation-specific retries; synthetic fixtures only."""
import copy
import numpy as np
import pytest
from foodvideocreator import v11_preprocess_adapters as adapter

def _row(translation, original="今天做豆腐"):
    box={"left":100,"top":100,"right":300,"bottom":300}
    return {"frames":[{"id":0,"scene":"content","subject_box":box.copy(),
      "uncertain":False,"overlays":[{"kind":"title","box":box.copy(),
      "text":original,"translation":translation,"confidence":0.95}]}]}

class Client:
    def __init__(self, answers):
        self.answers=list(answers); self.requests=[]; self.remembered=0
    def ask(self,prompt,parts,checkpoint=False):
        assert checkpoint
        self.requests.append((prompt,parts))
        return copy.deepcopy(self.answers.pop(0))
    def remember(self):
        self.remembered+=1

@pytest.fixture
def frame_batch(monkeypatch):
    frame=np.zeros((100,100,3),dtype=np.uint8)
    monkeypatch.setattr(adapter,"batches",lambda *args: iter([[(0,frame)]]))
    monkeypatch.setattr(adapter,"_parts",lambda *args: ["actual-frame-fixture"])
    monkeypatch.setattr(adapter,"ocr",lambda *args,**kwargs: [])
    return frame

def test_retry_requires_real_japanese_translation(frame_batch):
    c=Client([_row("Making tofu today"),_row("今日は豆腐を作る")])
    rows=adapter._source_frames(c,"fixture")
    assert rows[0]["overlays"][0]["translation"]=="今日は豆腐を作る"
    assert len(c.requests)==2 and c.remembered==1
    assert c.requests[0][1]==c.requests[1][1]
    assert "日本語" in c.requests[1][0]

@pytest.mark.parametrize("bad",["","English only","   "])
def test_retry_budget_fails_closed(frame_batch,bad):
    c=Client([_row(bad)]*3)
    with pytest.raises(RuntimeError,match="SCREEN_TEXT_TRANSLATION_MISSING"):
        adapter._source_frames(c,"fixture")
    assert len(c.requests)==3 and c.remembered==0

def test_missing_original_not_accepted(frame_batch):
    c=Client([_row("日本語"," ")]*3)
    with pytest.raises(RuntimeError,match="SCREEN_TEXT_TRANSLATION_MISSING"):
        adapter._source_frames(c,"fixture")
    assert c.remembered==0

def test_frame_coverage_is_not_bypassed(frame_batch):
    c=Client([{"frames":[]}])
    with pytest.raises(RuntimeError,match="FRAME_COVERAGE_INCOMPLETE"):
        adapter._source_frames(c,"fixture")
    assert len(c.requests)==1 and c.remembered==0
