#!/usr/bin/env python3
"""Resume Gemini WAV generation for the approved acorn tofu narration."""
from __future__ import annotations
import json
import os
import subprocess
import sys
import time
import wave
from pathlib import Path

REQ = Path('voice_batches/tic_acorn_tofu_20261122_08g_v1.json')
OUT = Path('voice_outputs/tic_acorn_tofu_20261122_08g_v1')
OUT.mkdir(parents=True, exist_ok=True)
req = json.loads(REQ.read_text(encoding='utf-8'))
assert len(req['lines']) == 19
assert req['profile']['voice_name'] == 'Puck'
assert req['profile']['model'] == 'gemini-3.8-flash-tts'
assert os.environ.get('GEMINI_API_KEY', '').strip(), 'Gemini key is missing'
manifest = {}
failed = {}
def valid_wav(path: Path):
    if not path.is_file() or path.stat().st_size <= 1000:
        return None
    try:
        with wave.open(str(path), 'rb') as wav:
            if wav.getnchannels() != 1 or wav.getsampwidth() != 2 or wav.getframerate() != 24000:
                return None
            duration = wav.getnframes() / wav.getframerate()
            return round(duration, 3) if duration > 0.2 else None
    except (OSError, EOFError, wave.Error):
        return None
def save():
    (OUT / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    (OUT / 'failed.json').write_text(json.dumps(failed, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
for line in req['lines']:
    lid = line['id']
    path = OUT / (lid + '.wav')
    duration = valid_wav(path)
    if duration is not None:
        manifest[lid] = duration
        print(f'reuse {lid} {duration}s', flush=True)
    elif path.is_file():
        path.unlink()
save()
for i, line in enumerate(req['lines'], 1):
    lid, spoken_text = line['id'], line['text']
    if lid in manifest:
        continue
    error = 'no attempt made'
    for attempt, model in enumerate(('gemini-3.8-flash-tts', 'gemini-3.8-flash-lite-tts', 'gemini-3.8-flash-tts'), 1):
        provider_req = {'text': spoken_text,
                        'output_path': str((OUT / (lid + '.wav')).resolve()),
                        'profile': dict(req['profile'], model=model)}
        try:
            p = subprocess.run([sys.executable, 'examples/gemini_voice_command.py'],
                               input=json.dumps(provider_req, ensure_ascii=False),
                               text=True, capture_output=True, timeout=65)
        except subprocess.TimeoutExpired:
            error = f'{model} timeout 65s'
            print(f'timeout {lid} attempt={attempt} model={model}', flush=True)
            continue
        if p.returncode == 0:
            duration = valid_wav(OUT / (lid + '.wav'))
            if duration is not None:
                manifest[lid] = duration
                failed.pop(lid, None)
                print(f'OK {i}/19 {lid}: {duration}s model={model}', flush=True)
                save()
                break
            error = 'unexpected WAV properties'
        else:
            error = (p.stderr or p.stdout or 'TTS provider failed')[-600:]
            print(f'failed {lid} attempt={attempt} model={model}: {error[-180:]}', flush=True)
            if 'API_KEY_INVALID' in error or 'monthly spending cap' in error:
                failed[lid] = error
                save()
                print(f'FATAL credential/spending-cap error, {len(manifest)}/19 done', flush=True)
                raise SystemExit(1)
        time.sleep(2)
    else:
        failed[lid] = error
        print(f'EXHAUSTED {lid}', flush=True)
    save()
print(f'FINAL {len(manifest)}/19 valid WAVs; missing {len(failed)}', flush=True)
if len(manifest) != 19:
    raise SystemExit(1)
