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


## 2026-11-30 — operational progress and latest limits
- Actual synthetic Gemini TTS, encrypted audio roundtrip and independent analysis/inspection calls passed in Actions run 46374887906. The old inspection defaults gemini-2.5-pro and gemini-2.5-flash-lite returned HTTP 404 on the repository's available API; gemini-3-flash-preview succeeded and is now the separate default inspection model. Actual user-footage quality is not implied.
- Subject-aware framing now uses per-frame subject bounding boxes to choose a conservative 75–80% fixed crop if every subject plus margin fits. If any box is missing/uncertain or the subject spans the image, preserve full width. This is not a dynamic camera tracker and real model box accuracy remains unverified.
- Temporal repair now attempts motion alignment to neighboring frames and requires agreement from two unmasked donors for large regions, with bounded local repair of small remaining areas. More than 40% masking, unavailable donors, or large safety-warning masks block rather than fabricate. Persistent wide overlays may still require a dedicated video-inpainting model; VFR remains blocked.
- Private runtime wrapper `foodvideocreator.v11_runtime` manages one-time key setup and immutable source submission:
```sh
# In the v11 branch checkout, on an authenticated private runtime.
# Provide GEMINI_API_KEY securely via the environment; never paste into ChatGPT or commit it.
python -m foodvideocreator.v11_runtime setup
python -m foodvideocreator.v11_runtime --assets /private/tic/resources submit job001 /private/tic/video.mp4 --authorized
python -m foodvideocreator.v11_runtime --assets /private/tic/resources user job001 OK
```
  Setup creates a keypair if absent, sends only the private PEM to the GitHub secret endpoint through authenticated gh, and never prints it. Submit copies authorized media outside the checkout, binds SHA-256 and starts preprocessing/auto-flow. This CLI is a callable attachment handoff, not an installed ChatGPT attachment event handler. The current connector cannot provision secrets or run an authenticated persistent private runtime; the exact remaining deployment dependency is an authenticated execution environment and its upload handoff. Do not mark as completed until these exist.
- 101 CI tests and two subtests passed in run 46375109514. Extended live tests and latest CI must be checked separately. No main merge.


## 2026-11-30 — quota fallback and desktop intake
- Extended actual smoke test 46375208836 passed speech QA and grounded search. Actual Gemini image generation failed; model probe 46375421023 returned HTTP 429 for all three image candidates. This is an external availability/quota constraint, not solved by repeated calls or fake images.
- When THUMBNAIL_BG is blocked, the job accepts a separately AI-generated background via `v11_runtime --assets ... background JOB IMAGE`. It is copied, hashed, bound to the exact master, resized only to the required 9:16 canvas, and subjected to the same independent visual QA. It is not a user approval and cannot bypass the completed thumbnail gate. ChatGPT image generation may supply this alternate background. This is a manual handoff, not an automatic invocation of ChatGPT's image tool from GitHub.
- Local desktop alternative: `scripts/tic_v11_mac_setup.sh` installs required tools after explicit invocation, uses existing GitHub login or prompts for it, provisions the transport secret, requests a Gemini API key locally without echo or saving it, and starts `v11_desktop`. The local GUI selects source video(s), preserves a private workspace, exposes explicit approval of displayed script/thumbnail hashes, BGM choice, interrupted job resume and alternate AI background intake. Final file path is shown only after publishing is complete. The new GUI has not been exercised on the user's Mac.
- To use the local alternative, clone this branch separately, extract the confirmed v11 resource bundle outside the checkout, and run:
```sh
git clone --branch tic-preprocess-qa-20261130 --single-branch https://github.com/saienjoy0/foodvideocreator.git tic-v11
cd tic-v11
bash scripts/tic_v11_mac_setup.sh "/path/to/resources"
```
  The Mac requires Homebrew, disk space, repository administrator or suitable secret-setting access, and an active Gemini API key. The setup script uses the official Noto CJK font source and verifies the exact required font face. No secret is sent in chat. The current ChatGPT container has no gh executable, GitHub authentication token or Gemini API key, so the local setup cannot be performed here. The actual ChatGPT Project attachment event bridge still does not exist; the local desktop is an explicitly separate alternative. Do not claim full in-Project deployment.


## 2026-11-30 — ephemeral voice transport and ChatGPT-side code bundle
This update supersedes the previous requirement to provision TIC_V11_TRANSPORT_PRIVATE_KEY for new jobs. The legacy static transport remains available only by explicit opt-in or for previously started static jobs.
- New default: ephemeral GitHub Actions worker creates an RSA key pair, publishes only the public key/session metadata artifact, waits for a request encrypted with RSA-OAEP SHA-256 and AES-256-GCM, and returns encrypted WAVs. Private key remains in runner temp; the request key remains in the private client workspace. No plaintext script or WAV is committed. The existing GEMINI_API_KEY secret remains required.
- The client validates exact run ID, commit SHA, job ID and public key hash before encrypting. Session identity, locked script/voice and WAV SHA are validated again on recovery. Partial success WAVs are retained across sessions and only missing locked lines are requested, bounded by session/time budgets. Persist the private client workspace until all WAVs have been recovered. Do not rerun the same ephemeral worker: its private key is different on a new run. Use a new session for missing lines.
- Actual connector-to-runner-to-container test: run 46381739315 succeeded using SDK 2.25.0, gemini-3.8-flash-lite-tts, synthetic Japanese text. The public artifact (15359175793) and encrypted result artifact (15358419011) were downloaded in this chat; WAV decrypted, exact request hash, WAV SHA-256 and PCM format verified; 0.730 s. Code bundle 46382690110 was also downloaded and its real client recovery/collection functions executed successfully on that result. No user footage was transferred.
- Network-isolated ChatGPT sessions can receive the code through the TIC v11 chat runtime bundle artifact. The bundle contains only source code, public workflow rules and pyproject metadata. Pin the exact commit and verify downloaded artifact SHA-256; never archive encrypted inbox directories, local keys, user media, resource ZIP or outputs. Bundle expires; regenerate if needed.
- In ChatGPT-assisted use, create a unique marker v11_ephemeral_sessions/JOB.json (version 1, random 32-hex job), locate the exact workflow run by marker commit, download tic-public-JOB, call v11_ephemeral_client.prepare in the private workspace, commit only request.enc.json ciphertext as v11_ephemeral_requests/JOB.enc.json, then download tic-result-JOB, recover and collect. Never put the AES key into the chat transcript or commit. This is a tool-driven in-turn route; it is not a persistent attachment callback.
- The default local CLI now uses ephemeral transport; its setup no longer requires repository secret-setting permission. GitHub authentication and a securely provided local Gemini API key are still needed for actual media analysis in a private runtime. Full ChatGPT Project attachment-to-runtime integration is not deployed. Image-model quota and real-material end-to-end quality remain separate limitations. No main merge.


## Project-scoped standing media authorization (2026-11-30)
The operator explicitly confirmed that every video submitted for the tic / tic 2 production workflow has already been cleared for editing and removal of original subtitles, logos and other overlays. For these project submissions, the chat/controller may record the operator's standing declaration and pass FVC_MEDIA_EDIT_AUTHORIZED=1 without repeatedly asking the same question. This declaration is not a verification of third-party licenses by the software. Preserve original files and attribution records, respect license and safety notices, and stop if a particular source contradicts the declaration. Do not apply it to other users, projects or arbitrary API callers. Keep the adapter's explicit authorization gate enabled; the project-aware controller supplies the flag. This resolves the repeated permission prompt only, not API connectivity, SDK installation or media QA. Never convert a blocked or untested run to PASS.


## 2026-11-30 — remote media / ASR / independent QA implementation
The ChatGPT runtime was confirmed to lack the local Gemini SDK, API credential and gh executable. Do not demand installation on the user's Mac merely to run the remote connector path.

### Implemented route
- `tic-v11-encrypted-media.yml` starts an ephemeral runner from a unique `v11_media_sessions/JOB.json` marker. It installs pinned google-genai 2.25.0, FFmpeg, OpenCV, Tesseract Chinese/Japanese packs and fonts, publishes an ephemeral RSA public-key artifact, and retrieves an authenticated encrypted media archive. The existing GEMINI_API_KEY secret is used only inside Actions.
- `v11_media_client` prepares ordered source video archives (stage00), final QA requests (actual final/body/thumbnail/payload), and generic Gemini JSON requests (ordered prompt/media parts, fixed model allowlist). Requests are AES-256-GCM encrypted, key sealed with RSA-OAEP SHA-256, split into 384 KiB chunks. The client verifies exact run/commit/job and public key hash, and the worker verifies ciphertext and every file hash. Results are encrypted authenticated artifacts. Local restore verifies original source SHA, final/master identity, actual mechanical QA and all required frame coverage before admission. BLOCKED cannot become PASS. Limits: 32 MiB total uncompressed input, 160 MiB output, 80 files, bounded job time and attempt budget; larger materials fail closed, not silently downsampled.
- `preprocess-admit` imports a restored PASS master only, with original-file and independent evidence checks. Local Gemini SDK/API key is not required for this command. It does not claim that later stages have run.
- `FVC_GEMINI_REMOTE_SPOOL=/private/job/spool` routes existing GeminiJSON providers to deterministic private pending requests. `V11_REMOTE_GEMINI_PENDING:ID` means process the request at spool/ID/request.json through prepare-rpc; download the encrypted result to spool/ID/session/download_result/result.enc, then resume the same stage. Actual remote responses are authenticated and hash-bound on every replay. Image generation uses the separate AI background handoff if remote SDK/image quota is unavailable. The final QA gate similarly emits `V11_REMOTE_FINAL_QA_PENDING:ID` at spool/final_ID/payload.json and accepts only a restored matching report. Neither pending condition is an approval nor a completion.
- An authenticated local gh client can automate the same steps through `v11_actions_media_bridge.run`. The current ChatGPT container does not have gh, so the chat controller uses its GitHub and Files connectors instead; it does not need local API credentials.

### Connector handoff and public-repository constraint
The repository is PUBLIC. The existing operator spec prohibits sending user video to the public repository. **Only synthetic test material was sent during implementation.** Do not upload actual user ciphertext unless the operator explicitly accepts that encrypted bytes (not readable video) can remain in public Git history; alternatively use an approved private transport. Media editing permission alone is not this consent. New public-ciphertext transfer is gated by `--allow-public-ciphertext` for connector export or `FVC_PUBLIC_CIPHERTEXT_ALLOWED=1` for gh. Never upload request.key, client.json, originals, plaintext prompts/transcripts, raw WAV, or unencrypted reference images. Keep the original attribution record and source unchanged.

Connector workflow, when the transfer policy permits:
1. Create unique marker, record its commit SHA; resolve the exact workflow run and download tic-media-public-JOB, verify run/commit/job/key SHA.
2. Local `python -m foodvideocreator.v11_media_client prepare SESSION_JSON JOB RUN_ID COMMIT PRIVATE_DIR SOURCE... --authorized`. For pending generic API calls use prepare-rpc; for final QA use prepare-final. Then `python -m foodvideocreator.v11_media_client handoff PRIVATE_DIR --allow-public-ciphertext`. Only the exported TXT paths listed in handoff/index.json are transfer inputs. Never include the private workspace or key.
3. The Files connector can upload the ciphertext-only TXT files to a unique temporary Library location. Use exact uploaded file IDs and read each with files.read, joining only base64_lines whitespace. For exact_json preserve exact bytes. Use the tool output directly inside the same tool orchestration, not the model's text transcript. Verify ASCII length and expected Git blob SHA after create_blob. Create a Git tree containing verified blob SHAs at v11_media_requests/JOB/part_XXXX.b64 and header.json; create commit on latest branch head and update with expected head, never force. Publish header and all chunks in one commit. Remove only temporary Library copies after successful publication.
4. Resolve the exact run result artifact tic-media-result-JOB, download/materialize and extract result.enc. Local restore with same PRIVATE_DIR. A failure workflow may still contain a valid encrypted BLOCKED report. Never mark it PASS. On PASS admit the same master with original source hashes; on BLOCKED inspect evidence, preserve original and do not advance.
5. For larger inputs than the tested cap, stop rather than silently reducing evidence or committing plaintext. A private bulk transport and wider limits are separate deployment work.

### Evidence and limitations
- Run 46398707661: actual Gemini frame analysis, source OCR with recognized title, Mandarin speech recognition output, independent inspection model and intentional-overlay detection, encryption roundtrip all passed on a synthetic three-frame clip. This was connectivity/coverage, not full preprocessing PASS.
- Actual connector transmission: run 46398313700 returned an authenticated BLOCKED report from a tiny synthetic clip. Another actual connector run 46399417931 used a synthetic illustrated food video with Mandarin narration via temporary Files text handoff and an atomic Git tree commit 64f985f67f45060b7a5b36fed96afc31e6de903f. Returned encrypted evidence was authenticated and input SHA matched; complete source analysis, two render/independent QA attempts ran, but residual text caused BLOCKED. English translation output was also observed. No user footage was transferred. Separately a 192 KiB encrypted synthetic payload was read from Files and transferred as a Git blob with an exactly matching expected Git SHA; this is not a full 32 MiB load test.
- Corrections: source OCR exact text now overrides an inaccurate Gemini text bbox, coordinates use explicit named fields; English-only translation is rejected and retried once. Both issues are covered by regression tests. New live acceptance run 46400852263 tests corrected source analysis/ASR, independent QA, generic JSON worker and full stage00; check actual conclusion before claiming completion.
- The new generic Gemini spool and final remote gate are implemented, not proof of automatic project attachment events or full real-material acceptance. GitHub API quota, real-frame inspection accuracy, secure private bulk transfer, persistent private keys and actual project integration still require verification. Never promise background continuation or use existing v10 project settings as if replaced. No main merge.

### Follow-up live acceptance
Run 46400852263 verified real video/OCR/ASR with Japanese output and independent inspection, the generic remote Gemini JSON worker, measured OCR alignment, and encrypted exchange. The first full stage00 attempt had frame findings; the second cleared frame checks but failed independent transcript completeness. Full stage00 remained BLOCKED. Consequently the coordinator now re-listens/reanalyzes the source audio on transcript-specific QA failure (without replacing verified source frame plans), records previous/new speech evidence, and allows a bounded third attempt. This is not permission to invent unclear words or bypass independent QA. Latest smoke and regression tests must be checked before reporting the complete stage.

### Operator decision — public encrypted transport approved
The operator explicitly selected public GitHub plus encrypted transfer for tic / tic 2, accepting the previously explained possibility that ciphertext remains in public Git history. For this operator's project workflow, the controller may supply the existing --allow-public-ciphertext and FVC_PUBLIC_CIPHERTEXT_ALLOWED=1 opt-in when needed, without repeating the consent question. This does not permit plaintext originals, private keys, credentials, source prompts, transcripts, or unencrypted media in public Git. Retain per-run ephemeral keys, authenticated encryption, exact run identity, chunk and input/output SHA checks, and all independent QA gates. Do not generalize consent to unrelated users or projects. Current public repository visibility remains unchanged. This records consent only; full production readiness still requires verified execution and QA.
