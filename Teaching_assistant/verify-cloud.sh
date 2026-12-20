#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
root="$PWD"
work="$(mktemp -d)"
port=18773
export STORAGE_DIR="$work/storage" ENABLE_CODE_SANDBOX=false
export LLM_PROVIDER=mock VLM_PROVIDER=mock ASR_PROVIDER=mock TTS_PROVIDER=mock OCR_PROVIDER=mock OMNI_PROVIDER=mock MULTIMODAL_GATEWAY_ENABLED=false
unset DATABASE_URL
cd backend
"$root/.venv/bin/python" -m uvicorn app.main:app --host 127.0.0.1 --port "$port" > "$work/server.log" 2>&1 &
pid=$!
trap 'kill "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true' EXIT
if ! "$root/.venv/bin/python" - "$port" <<'PY'
import json, sys, time, urllib.request
base = "http://127.0.0.1:" + sys.argv[1]
for attempt in range(50):
    try:
        with urllib.request.urlopen(base + "/api/v1/health", timeout=1) as response:
            health = json.load(response)
        break
    except OSError:
        time.sleep(0.2)
else:
    raise RuntimeError("health endpoint did not start")
print("health:", json.dumps(health, ensure_ascii=False))
for path in ("/preview", "/preview-assets/preview_app.js", "/api/v1/courses"):
    with urllib.request.urlopen(base + path, timeout=3) as response:
        content = response.read()
        assert response.status == 200 and content, (path, response.status)
        print(f"{path}: {response.status} ({len(content)} bytes)")
PY
then cat "$work/server.log"; exit 1; fi
"$root/.venv/bin/python" -m pytest -q tests/test_r7_preview_ui.py tests/test_milestone1_ingest.py tests/test_milestone2_alignment.py
