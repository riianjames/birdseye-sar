# birdseye-sar v0.1 — separate recorded-footage prototype

Four stages: create mission, import footage, review findings, publish clues. TwelveLabs is the only AI provider. Do not use for operational clearance or as a sole SAR decision tool. No live streaming.

## Run on a Mac
Install Python 3.11+ and FFmpeg (e.g. `brew install ffmpeg`), then:
```sh
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```
Edit `.env` locally, adding a strong access code and your TwelveLabs key. Run `python app.py` and open http://localhost:8000. Browser Basic authentication accepts any username and the configured access code as password. Do not commit `.env`.

## Publish separately on Render
Create a NEW private GitHub repository `birdseye-sar`, upload all source files including Dockerfile and hidden ignore files, then create a NEW Render Web Service using Docker, one instance, and a persistent disk. Set DATA_DIR to the mounted disk path, BIRDSEYE_ACCESS_CODE to a strong random password, and TWELVELABS_API_KEY. Do not change the existing RIDGELINE service. Confirm pricing and disk capacity before selecting paid resources. For field use, a local workstation is preferable to transferring raw footage twice. Free Render storage is ephemeral and insufficient for large missions. Use TLS for any remote access; the shared access code is prototype protection, not enterprise identity management. Do not expose real incident footage on public services without authorization. Set CALTOPO_CREDENTIAL_ID, CALTOPO_CREDENTIAL_SECRET, CALTOPO_MAP_ID only for a team-approved test map; never use a real incident map during testing.

## Implemented workflow
- Multi-file sequential chunk uploads (8 MiB chunks), up to 10 GiB/file. Worker automatically processes completed files while further files upload. Original video retained. Cloud multipart upload for >200 MB. One worker, one flight at a time. No browser-controlled manual localization.
- Six general Marengo queries plus optional reported subject; first ten ranked clips per query, overlapping hits merged. This is not exhaustive and can miss clues. One midpoint frame per candidate; overlapping Pegasus crops, selective 2×2 refinement; uncertain matches also annotated and labelled. No invented red circles for no-match. All Marengo findings remain even when localization fails. Usage limits pause a flight; retry is explicit and may repeat a charge. Persistent mission files retain completed work on durable disk. Interrupted upload/cloud transfer does not automatically resume; retry may reupload; no full storage quotas or deletion UI yet.
- Matching SRT sidecar filenames and timestamped latitude/longitude, nearest sample within two seconds. No generic DJI/Autel flight log support yet. Verify sync. GPS means aircraft position, not subject location.
- Review status and notes; GeoJSON export of reviewed GPS clues and aircraft tracks; signed CalTopo Teams marker request after explicit confirmation. Direct flight-track publication not included; tracks export via GeoJSON. CalTopo credentials required; publication pending lock prevents duplicate submissions if response is uncertain. Check test map manually if uncertain.

## Validation / limitations
Syntax checks and isolated helper tests only; no authenticated TwelveLabs or CalTopo calls, no real multi-GB upload or 20-minute flight test. Browser and deployment testing required. No hosted demo mission included, no accounts/role management, no automatic browser upload recovery, no offline service worker. No operational accuracy validation. Ensure adequate disk, API quota, network and security before field tests. Current source is intentionally separate from RIDGELINE.
