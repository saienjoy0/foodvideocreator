# TIC v11 production migration runbook — 2026-11-30

## Status
Development branch only: tic-preprocess-qa-20261130 (PR #2). Do not merge into main until the operational checks below succeed. This branch contains actual OCR, local restoration, Gemini media/ASR/research/voice/image providers, independent frame inspection, encrypted voice transport, internal gates, exact-text audio scheduling, constant-gain mixing, reference thumbnail drawing and final prefix QA. Synthetic tests do not establish real-material semantic accuracy.

## One-time private runtime setup
Use a private working directory outside the public checkout for media, secrets, ZIP resources, database and outputs. The resources folder in the user's confirmed v11 ZIP is the assets directory. Do not commit any of these. Required: Python 3.11+, FFmpeg/FFprobe, Tesseract with eng/jpn/chi_sim/chi_tra, Noto Sans Mono CJK JP Bold, GitHub CLI authenticated with access to the repository, and Gemini API credentials. Install in the development checkout:
```sh
python -m pip install -e '.[v11]'
```

Create the encrypted voice transport key only once (in the private runtime; do not print or paste the private key in chat):
```sh
umask 077
mkdir -p "$HOME/.tic-v11"
python -m foodvideocreator.v11_voice_transport keygen "$HOME/.tic-v11/runner-private.pem" "$HOME/.tic-v11/runner-public.pem"
gh secret set TIC_V11_TRANSPORT_PRIVATE_KEY --repo saienjoy0/foodvideocreator < "$HOME/.tic-v11/runner-private.pem"
export FVC_TRANSPORT_PUBLIC_KEY="$HOME/.tic-v11/runner-public.pem"
export FVC_REQUIRE_PREPROCESS=1
```
The runner also requires the existing GEMINI_API_KEY repository secret. The private runtime needs its own GEMINI_API_KEY provided securely via environment/secret manager, not via a public commit or chat message. Key provisioning and GitHub authentication cannot be performed by the GitHub connector that only edits repository files. Keep the private runtime directory across executions. The public repository receives only authenticated encrypted voice requests and result artifacts.

## Run a new authorized-media job
Set FVC_MEDIA_EDIT_AUTHORIZED=1 only for footage whose edits and removal of overlays are permitted. Set FVC_LOGO_TEMPLATES to a private directory of real logo reference images if available (the independent model still scans frames without them). Use a distinct project/job directory per source. From the development checkout:
```sh
export FVC_MEDIA_EDIT_AUTHORIZED=1
fvc --db /private/tic/job.db --project example --artifacts /private/tic/artifacts --assets-dir /private/tic/resources init
fvc --db /private/tic/job.db --project example --artifacts /private/tic/artifacts --assets-dir /private/tic/resources preprocess-import --job-dir /private/tic/preprocess --timeout 7200 /private/tic/input.mp4
```
The preprocessing command auto-starts v11 editorial stages after PASS. Use the same database, project, resources and artifact paths in subsequent `fvc ... user OK` / BGM selection commands. Normal A stops for script approval and finished-thumbnail approval, with exceptions for failed QA, insufficient evidence, BGM selection and BASE. An actual ChatGPT attachment event is not wired to a persistent private runtime by this branch; an authorized upload-to-CLI bridge still needs to be provided by the deployment environment.

## Operational acceptance checklist (not yet verified)
- Set transport secret, confirm SDK 2.25.0 and actual model availability/quota; verify encrypted workflow and download on a non-private smoke input.
- Run authorized real video with Chinese overlay and speech, and a natural-audio video; confirm completeness, acceptable repair, semantic coverage and framing. Current cleaner supports CFR only and local bounded masks; it blocks VFR and large masks, not a general-purpose temporal inpainting model. Geometry currently retains full width as conservative fallback instead of automatically tracking subject crop.
- Check actual natural TTS speech, voice selection, failed-line-only retry, RMS, subtitles, 270x480 reference match, 0.1s prefix and complete output decoding. If actual speech does not fit, require revised script approval; no acceleration or silent modification.
- Verify private runtime/attachment bridge and end-to-end production on an actual job before declaring readiness. No real user material/API responses were used in the synthetic CI tests.
- Use separate independent analysis/review models and inspect actual frame evidence. Full-frame calls can be slow/costly; bounded time and retry limits may block. Do not lower QA just to pass.
