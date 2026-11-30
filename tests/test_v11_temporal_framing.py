import numpy as np
import pytest
from foodvideocreator.v11_framing import framing
from foodvideocreator.v11_temporal_repair import temporal_repair,mask_for
from foodvideocreator.preprocess_render import geometry

def test_subject_aware_crop_and_fallback():
    rows=[{"scene":"content","subject_box":[20,100,360,900]},{"scene":"product","subject_box":[250,100,540,900]}]
    f=framing(rows,1920,1080)
    assert f["mode"]=="tracked_subject_union" and f["retain_width"]==.75
    assert f["crop_x"]<=38 and f["crop_x"]+1440>=1133
    assert f'crop=1440:ih:{f["crop_x"]}:0' in geometry({"width":1920,"height":1080},f["retain_width"],f["crop_center"])
    assert framing(rows+[{"scene":"content","subject_box":[900,100,990,900]}],1920,1080)["retain_width"]==1
    assert framing([{"scene":"content"}],1920,1080)["retain_width"]==1
    assert framing(rows,720,1280)["mode"]=="native"

def test_large_temporal_mask_with_two_clean_donors():
    clean=np.full((240,320,3),100,np.uint8)
    item={"kind":"title","box":[200,250,800,700]}
    damaged=clean.copy(); damaged[60:168,64:256]=240
    mask=mask_for(damaged,[item])
    assert .20<np.mean(mask>0)<.40
    out=temporal_repair(damaged,[item],[(clean,[]),(clean.copy(),[])])
    assert np.array_equal(out,clean)
    with pytest.raises(RuntimeError,match="DONORS_INSUFFICIENT"):
        temporal_repair(damaged,[item],[(clean,[])])
    with pytest.raises(RuntimeError,match="MASK_TOO_LARGE"):
        temporal_repair(damaged,[{"kind":"title","box":[0,0,1000,1000]}],[(clean,[]),(clean,[])])
