#!/usr/bin/env python3
"""Resume the approved 19-line acorn TTS job without regenerating saved valid WAVs.
Uses a bounded three-worker pool to avoid one API timeout blocking all other lines.
"""
from __future__ import annotations
import concurrent.futures
import json
import os
import subprocess
import threading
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
assert os.environ.get('GEMINI_API_KEY', '').strip(), 'Missing GEMINI_API_KEY'

def valid_wav(path):
    if not path.is_file() or path.stat().st_size < 2000:
        return None
    try:
        with wave.open(str(path), 'rb') as f:
            if (f.getnchannels(), f.getsampwidth(), f.getframerate()) != (1, 2, 24000):
                return None
            n = f.getnframes()
            if n < 4800 or len(f.readframes(n)) != 2 * n:
                return None
            return round(n / 24000, 3)
    except (OSError, EOFError, wave.Error):
        return None

manifest = {}
failed = {}
for line in req['lines']:
    duration = valid_wav(OUT / (line['id'] + '.wav'))
    if duration is not None:
        manifest[line['id']] = duration
        print('REUSED', line['id'], duration, flush=True)

def save():
    (OUT / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    (OUT / 'failed.json').write_text(json.dumps(failed, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

save()
stop_for_credentials = threading.Event()

def make_one(line):
    lid = line['id']
    if stop_for_credentials.is_set():
        return lid, None, 'FATAL: Gemini credential or spending cap problem on this run'
    path = OUT / (lid + '.wav')
    last_error = 'not attempted'
    # Primary proven voice first; faster Lite fallback keeps the same Puck direction and exact text.
    for model in ['gemini-3.8-flash-tts', 'gemini-3.8-flash-lite-tts', 'gemini-2.5-flash-preview-tts']:
        if stop_for_credentials.is_set():
            return lid, None, 'FATAL: Gemini credential or spending cap problem on this run'
        if valid_wav(path):
            return lid, valid_wav(path), None
        if path.exists():
            path.unlink()
        provider_req = {
            'text': line['text'],
            'output_path': str(path.resolve()),
            'profile': dict(req['profile'], model=model),
        }
        try:
            process = subprocess.run(
                [sys.executable, 'examples/gemini_voice_command.py'],
                input=json.dumps(provider_req, ensure_ascii=False),
                capture_output=True, text=True, timeout=90 if model == 'gemini-2.5-flash-preview-tts' else 150,
            )
        except subprocess.TimeoutExpired:
            last_error = f'{model}: 150s timeout'
            print('TIMEOUT', lid, model, flush=True)
            continue
        if process.returncode == 0:
            seconds = valid_wav(path)
            if seconds:
                print('OK', lid, model, seconds, flush=True)
                return lid, seconds, None
            last_error = f'{model}: invalid WAV'
        else:
            last_error = (process.stderr or process.stdout or 'provider failed')[-500:]
            print('ERROR', lid, model, last_error[-150:], flush=True)
            if 'API_KEY_INVALID' in last_error or 'monthly spending cap' in last_error:
                stop_for_credentials.set()
                return lid, None, 'FATAL: ' + last_error
        time.sleep(3)
    return lid, None, last_error

remaining = [line for line in req['lines'] if line['id'] not in manifest]
print(f'BATCH: {len(manifest)} already valid; {len(remaining)} missing', flush=True)
fatal = False
with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
    futures = [pool.submit(make_one, line) for line in remaining]
    for future in concurrent.futures.as_completed(futures):
        lid, duration, error = future.result()
        if duration:
            manifest[lid] = duration
        else:
            failed[lid] = error
            if error and error.startswith('FATAL:'):
                fatal = True
        save()
print(f'FINISHED: {len(manifest)}/19; {len(failed)} failed; fatal={fatal}', flush=True)
if len(manifest) != 19:
    raise SystemExit(1)
