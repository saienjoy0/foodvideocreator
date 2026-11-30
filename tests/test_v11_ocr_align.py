import pytest
from foodvideocreator.v11_ocr_align import align,named_box,japanese_translation

def test_measured_ocr_corrects_wrong_model_position():
    words=[{"text":"今天","box":[86,479,234,509]},{"text":"做","box":[157,475,187,523]},{"text":"豆腐","box":[187,479,234,509]}]
    box,source=align("今天做豆腐",words,360,640,[159,495,433,545])
    assert source=="ocr_exact_text"
    assert box==[1000*86/360,1000*475/640,1000*234/360,1000*523/640]
    assert box[1]>700
    with pytest.raises(RuntimeError,match="NAMED_BOX"):named_box([1,2,3,4])
    assert named_box({"left":1,"top":2,"right":3,"bottom":4})==[1,2,3,4]

def test_translation_language_guard():
    assert japanese_translation("今日は豆腐を作ります")
    assert japanese_translation("豆腐")
    assert not japanese_translation("Making tofu today")
    assert not japanese_translation("")
