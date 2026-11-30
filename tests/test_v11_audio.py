import json
import subprocess
import pytest
from foodvideocreator.v11_audio import source_audio_policy, measure_audio, fixed_gain_plan, render_fixed_mix
from foodvideocreator.media import ffprobe
from foodvideocreator.subtitles import build_ass

def video(path, volume):
    args=["ffmpeg","-v","error","-y","-f","lavfi","-i","testsrc2=size=180x320:rate=30:duration=1.2"]
    if volume is not None:
        args+=["-f","lavfi","-i","sine=frequency=440:duration=1.2","-af",f"volume={volume}","-c:a","aac"]
    subprocess.run(args+["-c:v","libx264","-pix_fmt","yuv420p",str(path)],check=True)

def wave(path, freq, duration, volume):
    subprocess.run(["ffmpeg","-v","error","-y","-f","lavfi","-i",f"sine=frequency={freq}:duration={duration}","-af",f"volume={volume}",str(path)],check=True)

@pytest.mark.parametrize("volume,expected",[(None,False),(0,False),(.001,False),(1,True)])
def test_audio_audibility(tmp_path,volume,expected):
    src=tmp_path/"source.mp4"; video(src,volume)
    assert source_audio_policy(src)["audible"] is expected

def test_fixed_ratio_and_no_dynamic_gain(tmp_path):
    src=tmp_path/"src.wav"; voice=tmp_path/"voice.wav"
    wave(src,440,1,1); wave(voice,880,.5,3)
    plan=fixed_gain_plan(measure_audio(src),measure_audio(voice),None)
    assert plan["voice_to_original_rms"]==pytest.approx(2)
    assert plan["constant_gain"] and not plan["ducking"]
    assert plan["peak_bound"]<=.85+1e-8

def test_render_with_audible_source(tmp_path):
    src=tmp_path/"source.mp4"; video(src,1)
    voice=tmp_path/"voice.wav"; wave(voice,880,.4,3)
    ass=build_ass([{"start":0,"end":.4,"text":"声"}],tmp_path/"sub.ass",width=180,height=320)
    out=tmp_path/"out.mp4"
    render_fixed_mix(src,ass,out,voice_path=voice)
    qa=json.loads(out.with_suffix(".audio_qa.json").read_text())
    assert qa["voice_to_original_rms"]==pytest.approx(2)
    assert qa["output_stats"]["peak"]<1
    assert ffprobe(out)["frame_count"]==ffprobe(src)["frame_count"]
    # Verify original 440 Hz amplitude before and after voice ends, not just plan metadata.
    import array, math
    p=subprocess.run(["ffmpeg","-v","error","-i",str(out),"-ac","1","-ar","48000","-f","f32le","-"],capture_output=True,check=True)
    a=array.array("f",p.stdout)
    def amplitude(start):
        x=a[round(start*48000):round((start+.15)*48000)]
        re=sum(v*math.cos(2*math.pi*440*i/48000) for i,v in enumerate(x))
        im=sum(v*math.sin(2*math.pi*440*i/48000) for i,v in enumerate(x))
        return 2*math.hypot(re,im)/len(x)
    assert amplitude(.12)==pytest.approx(amplitude(.75),rel=.10)

def test_quiet_requires_removal_and_bgm(tmp_path):
    src=tmp_path/"source.mp4"; video(src,.001)
    voice=tmp_path/"voice.wav"; wave(voice,880,.4,1)
    bgm=tmp_path/"bgm.wav"; wave(bgm,220,.3,1)
    ass=build_ass([{"start":0,"end":.4,"text":"声"}],tmp_path/"sub.ass",width=180,height=320)
    out=tmp_path/"out.mp4"
    with pytest.raises(RuntimeError,match="SOURCE_AUDIO_POLICY_MISMATCH"):
        render_fixed_mix(src,ass,out,voice_path=voice,bgm_path=bgm)
    with pytest.raises(RuntimeError,match="BGM_SELECTION_REQUIRED"):
        render_fixed_mix(src,ass,out,voice_path=voice,preserve_original_audio=False)
    render_fixed_mix(src,ass,out,voice_path=voice,bgm_path=bgm,preserve_original_audio=False)
    qa=json.loads(out.with_suffix(".audio_qa.json").read_text())
    assert "original" not in qa["gains"]
    assert ffprobe(out)["frame_count"]==ffprobe(src)["frame_count"]
    wave(voice,880,2,1)
    with pytest.raises(RuntimeError,match="TOO_LONG_NO_SPEEDUP"):
        render_fixed_mix(src,ass,out,voice_path=voice,bgm_path=bgm,preserve_original_audio=False)
