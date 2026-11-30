import subprocess
import pytest
from PIL import Image
from foodvideocreator.media import prepend_thumbnail, ffprobe, _decoded_frame_hashes, audio_content_md5

@pytest.mark.parametrize("fps,audio", [(30,True),(30,False),(25,False)])
def test_prepend_preserves_every_body_frame_and_audio(tmp_path,fps,audio):
    src=tmp_path/"source.mp4"; out=tmp_path/"final.mp4"; thumb=tmp_path/"thumb.png"
    Image.new("RGB",(1080,1920),(180,80,40)).save(thumb)
    args=["ffmpeg","-v","error","-y","-f","lavfi","-i",f"testsrc2=size=180x320:rate={fps}:duration=1.2"]
    if audio:
        args += ["-f","lavfi","-i","sine=frequency=440:duration=1.2","-c:a","aac"]
    args += ["-c:v","libx264","-pix_fmt","yuv420p",str(src)]
    subprocess.run(args,check=True)
    r=prepend_thumbnail(src,thumb,out)
    assert r["mode"]=="prepend_0_1s"
    assert r["thumbnail_frames"]==max(1,round(fps*.1))
    assert ffprobe(out)["frame_count"]==ffprobe(src)["frame_count"]+r["thumbnail_frames"]
    assert _decoded_frame_hashes(out)[r["thumbnail_frames"]:]==_decoded_frame_hashes(src)
    assert audio_content_md5(src)==audio_content_md5(out)
    if audio:
        assert abs(r["audio_shift"]-r["thumbnail_duration"])<=.002
    else:
        assert r["audio_shift"] is None
    assert r["decode"]["result"]=="PASS"

def test_reject_wrong_aspect(tmp_path):
    src=tmp_path/"src.mp4"; thumb=tmp_path/"thumb.png"; out=tmp_path/"out.mp4"
    Image.new("RGB",(200,200)).save(thumb)
    subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","color=s=180x320:r=30:d=0.2","-c:v","libx264",str(src)],check=True)
    with pytest.raises(RuntimeError,match="ASPECT_MISMATCH"):
        prepend_thumbnail(src,thumb,out)
    assert not out.exists()
