from foodvideocreator.preprocess_render import make_timeline, geometry, atempo


def test_intro_move_not_copy():
    timeline,speed=make_timeline([{"start":0,"end":120},{"start":5,"end":65}],False,True)
    assert timeline==[(1,50.0,65.0),(0,0.0,120.0),(1,5.0,50.0)]
    assert speed==180/175


def test_no_reorder_if_short_or_already_has_product():
    for duration,opening,ending in [(119.99,False,True),(120,True,True),(120,False,False)]:
        assert make_timeline([{"start":0,"end":duration}],opening,ending)[0]==[(0,0.0,duration)]


def test_tail_across_clips():
    assert make_timeline([{"start":0,"end":120},{"start":2,"end":7}],False,True)[0]==[(0,110.0,120.0),(1,2.0,7.0),(0,0.0,110.0)]


def test_framing_and_tempo():
    assert "crop=1440" in geometry({"width":1920,"height":1080},0.75)
    assert "crop" not in geometry({"width":720,"height":1280},0.75)
    assert atempo(4).startswith("atempo=2,")
