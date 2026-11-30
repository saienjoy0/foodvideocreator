"""Fixed-gain v11 audio policy. No compressor, ducking or time stretching."""
from __future__ import annotations
import array
import math
import subprocess
import sys
from .v11_config import config

# Provisional audibility criterion. Can be tuned after user acceptance tests.
AUDIBLE_RMS_DB = -50.0
AUDIBLE_PEAK_DB = -40.0
VOICE_ACTIVITY_DB = -50.0
HEADROOM = 0.85
RATE = 48000
CHANNELS = 2
WINDOW = 960 * CHANNELS


def db_amplitude(db):
    return 10.0 ** (db / 20.0)


def measure_audio(path, *, duration=None):
    """Decode actual samples; use full-track RMS for the source, active 20ms RMS for voice."""
    args = ["ffmpeg", "-v", "error", "-xerror", "-i", str(path), "-map", "0:a:0"]
    if duration is not None:
        args += ["-t", str(duration)]
    args += ["-ac", str(CHANNELS), "-ar", str(RATE), "-f", "f32le", "-"]
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    count = total = peak = active_total = active_count = 0
    threshold = db_amplitude(VOICE_ACTIVITY_DB) ** 2
    try:
        while True:
            raw = proc.stdout.read(WINDOW * 4)
            if not raw:
                break
            a = array.array("f", raw)
            if sys.byteorder != "little":
                a.byteswap()
            n = len(a)
            if not n or n % CHANNELS:
                raise RuntimeError("AUDIO_SAMPLE_FORMAT_INVALID")
            energy = math.fsum(x*x for x in a)
            p = max(abs(x) for x in a)
            if not math.isfinite(energy) or not math.isfinite(p):
                raise RuntimeError("AUDIO_NONFINITE")
            count += n
            total += energy
            peak = max(peak, p)
            if energy / n >= threshold:
                active_total += energy
                active_count += n
    finally:
        proc.stdout.close()
        if proc.wait() != 0:
            raise RuntimeError("AUDIO_DECODE_FAILED")
    if not count:
        raise RuntimeError("AUDIO_EMPTY_STREAM")
    return {"rms":math.sqrt(total/count), "peak":peak,
            "active_rms":math.sqrt(active_total/active_count) if active_count else 0.0,
            "sample_count":count, "active_sample_count":active_count}


def audible(stats):
    # Preserve even intermittent sounds with clearly audible peaks.
    return stats is not None and (stats["rms"] >= db_amplitude(AUDIBLE_RMS_DB)
                                 or stats["peak"] >= db_amplitude(AUDIBLE_PEAK_DB))


def source_audio_policy(path):
    from .media import ffprobe
    info = ffprobe(path)
    stats = measure_audio(path) if info["audio_present"] else None
    keep = audible(stats)
    return {"audio_track":info["audio_present"],"audible":keep,
            "preserve_original":keep,"bgm_required":not keep,"source_stats":stats,
            "thresholds_db":{"rms":AUDIBLE_RMS_DB,"peak":AUDIBLE_PEAK_DB}}


def fixed_gain_plan(original, voice, bgm, *, bgm_ratio=None):
    """Compute constant linear gains with conservative peak headroom.
    Source full-track RMS : active voice RMS = 1 : 2.
    BGM must not be added over an audible source under v11.
    """
    cfg = config()
    if original is not None and bgm is not None:
        raise RuntimeError("V11_BGM_WITH_AUDIBLE_SOURCE_FORBIDDEN")
    if voice is not None and voice["active_rms"] <= 0:
        raise RuntimeError("V11_VOICE_SILENT")
    gains = {}
    if original is not None:
        if not audible(original):
            raise RuntimeError("V11_QUIET_SOURCE_MUST_BE_REMOVED")
        gains["original"] = 1.0
    if voice is not None:
        gains["voice"] = (cfg["voice"]["rms_ratio_voice_to_original"] *
                          original["rms"]/voice["active_rms"]) if original is not None else 1.0
    if bgm is not None:
        if bgm["rms"] <= 0:
            raise RuntimeError("V11_BGM_SILENT")
        ratio = cfg["bgm"]["default_voice_amplitude_ratio"] if bgm_ratio is None else float(bgm_ratio)
        if not 0 < ratio <= 1:
            raise ValueError("invalid BGM ratio")
        gains["bgm"] = ratio * voice["active_rms"]/bgm["rms"] if voice is not None else ratio
    stats = {"original":original,"voice":voice,"bgm":bgm}
    bound = sum(stats[k]["peak"]*v for k,v in gains.items())
    factor = min(1.0, HEADROOM/bound) if bound else 1.0
    gains = {k:v*factor for k,v in gains.items()}
    ratio = (voice["active_rms"]*gains["voice"]/(original["rms"]*gains["original"])
             if original is not None and voice is not None else None)
    return {"gains":gains,"voice_to_original_rms":ratio,"peak_bound":bound*factor,
            "source_stats":original,"voice_stats":voice,"bgm_stats":bgm,
            "constant_gain":True,"ducking":False}


def render_fixed_mix(source_video, ass_path, output, *, voice_path=None,
                     bgm_path=None, bgm_volume=None, preserve_original_audio=True):
    """Render without changing voice speed; pad/trim audio only to body duration."""
    from pathlib import Path
    from .media import ffprobe, run
    import json
    info = ffprobe(source_video)
    duration = info["duration"]
    policy = source_audio_policy(source_video)
    if bool(preserve_original_audio) != policy["preserve_original"]:
        raise RuntimeError("V11_SOURCE_AUDIO_POLICY_MISMATCH")
    if policy["bgm_required"] and bgm_path is None:
        raise RuntimeError("V11_BGM_SELECTION_REQUIRED")
    original = policy["source_stats"] if preserve_original_audio else None
    voice = measure_audio(voice_path) if voice_path else None
    if voice and voice["sample_count"]/(RATE*CHANNELS) > duration + .005:
        raise RuntimeError("V11_SCRIPT_TOO_LONG_NO_SPEEDUP")
    bgm = measure_audio(bgm_path) if bgm_path else None
    plan = fixed_gain_plan(original, voice, bgm, bgm_ratio=bgm_volume)
    inputs = ["-i",str(source_video)]
    idx = {}
    if original is not None:
        idx["original"] = 0
    if voice_path:
        idx["voice"] = 1
        inputs += ["-i",str(voice_path)]
    if bgm_path:
        idx["bgm"] = 1 + bool(voice_path)
        inputs += ["-stream_loop","-1","-i",str(bgm_path)]
    ass = str(Path(ass_path).resolve()).replace("\\","\\\\").replace(":","\\:").replace("'","\\'")
    filters = [f"[0:v]ass='{ass}'[v]"]
    labels = []
    for key, i in idx.items():
        gain = plan["gains"][key]
        filters.append(f"[{i}:a:0]aresample={RATE},aformat=channel_layouts=stereo,"
                       f"volume={gain:.12f},apad=whole_dur={duration:.9f},"
                       f"atrim=duration={duration:.9f},asetpts=PTS-STARTPTS[{key}]")
        labels.append(f"[{key}]")
    if len(labels)>1:
        filters.append("".join(labels)+f"amix=inputs={len(labels)}:duration=longest:normalize=0:dropout_transition=0[a]")
        audio_map = "[a]"
    else:
        audio_map = labels[0] if labels else None
    output = Path(output)
    output.parent.mkdir(parents=True,exist_ok=True)
    args = ["ffmpeg","-v","error","-xerror","-y",*inputs,"-filter_complex",";".join(filters),"-map","[v]"]
    args += ["-map",audio_map,"-c:a","aac","-b:a","192k"] if audio_map else ["-an"]
    args += ["-c:v","libx264","-pix_fmt","yuv420p","-movflags","+faststart","-vsync","0",str(output)]
    run(args)
    measured = measure_audio(output) if audio_map else None
    if measured and measured["peak"] >= 1.0:
        raise RuntimeError("V11_MIX_CLIPPING")
    report = {"source_policy":policy,**plan,"output_stats":measured}
    output.with_suffix(".audio_qa.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
    return output
