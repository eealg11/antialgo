#!/usr/bin/env bash
set -euo pipefail

# Cloud Run(asharpalgo-server) 배포 후 생성된 URL을
# GAS 웹앱 웹훅(doPost)으로 자동 업로드(PropertiesService 동기화)하는 스크립트

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="${SCRIPT_DIR}/.env"

if [[ -f "${ENV_FILE}" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "${ENV_FILE}"
  set +a
fi

SERVICE_NAME="${CLOUD_RUN_SERVICE_NAME:-asharpalgo-server}"
REGION="${CLOUD_RUN_REGION:-us-central1}"
WEBHOOK_URL="${GAS_WEBHOOK_URL:-}"
SKIP_DEPLOY="${SKIP_DEPLOY:-false}"
GCLOUD_BIN="${GCLOUD_BIN:-gcloud}"

if ! command -v "${GCLOUD_BIN}" >/dev/null 2>&1; then
  if [[ -x "${HOME}/google-cloud-sdk/bin/gcloud" ]]; then
    GCLOUD_BIN="${HOME}/google-cloud-sdk/bin/gcloud"
  fi
fi

if [[ -z "${WEBHOOK_URL}" ]]; then
  echo "[ERROR] GAS_WEBHOOK_URL 환경 변수 또는 ${ENV_FILE} 설정이 필요합니다." >&2
  exit 1
fi

if [[ "${SKIP_DEPLOY}" != "true" ]]; then
  echo "[1/4] Cloud Run 배포 시작: ${SERVICE_NAME} (${REGION})"
  DEPLOY_ARGS=(
    run deploy "${SERVICE_NAME}"
    --source "${SCRIPT_DIR}/server"
    --region "${REGION}"
    --allow-unauthenticated
    --port 8080
    --quiet
  )
  if [[ -n "${GEMINI_API_KEY:-}" ]]; then
    DEPLOY_ARGS+=(--set-env-vars "GEMINI_API_KEY=${GEMINI_API_KEY}")
  fi
  "${GCLOUD_BIN}" "${DEPLOY_ARGS[@]}"
else
  echo "[1/4] SKIP_DEPLOY=true 설정으로 기존 Cloud Run URL을 조회합니다."
fi

echo "[2/4] 배포된 Cloud Run URL 추출 중..."
SERVICE_URL="$("${GCLOUD_BIN}" run services describe "${SERVICE_NAME}" \
  --region "${REGION}" \
  --format='value(status.url)')"

if [[ -z "${SERVICE_URL}" ]]; then
  echo "[ERROR] Cloud Run 서비스 URL을 가져오지 못했습니다." >&2
  exit 1
fi
echo "      -> SERVICE_URL=${SERVICE_URL}"

echo "[3/4] Cloud Run /health 상태 확인 중..."
HEALTH_CODE="$(curl -sS -o /dev/null -w "%{http_code}" "${SERVICE_URL}/health")"
if [[ "${HEALTH_CODE}" != "200" ]]; then
  echo "[ERROR] /health 검증 실패 (HTTP ${HEALTH_CODE})" >&2
  exit 1
fi
echo "      -> /health HTTP 200 OK"

echo "[4/4] GAS 웹훅으로 URL 자동 동기화 중..."
SYNC_CODE="$(curl -sS -L -o /tmp/asharp_gas_sync.out -w "%{http_code}" \
  -H "Content-Type: application/json" \
  -d "{\"serviceName\":\"${SERVICE_NAME}\",\"serviceUrl\":\"${SERVICE_URL}\"}" \
  "${WEBHOOK_URL}")"
SYNC_RESP="$(cat /tmp/asharp_gas_sync.out)"
rm -f /tmp/asharp_gas_sync.out

if [[ "${SYNC_CODE}" == "200" ]] && python3 -c '
import json, sys
try:
    data = json.loads(sys.argv[1])
    sys.exit(0 if data.get("success") else 1)
except Exception:
    sys.exit(1)
' "${SYNC_RESP}"; then
  echo "      -> 웹훅 응답: ${SYNC_RESP}"
  echo "[DONE] Cloud Run URL이 GAS 스크립트 속성에 자동 업로드되었습니다."
else
  echo "      -> [WARN] GAS 웹훅 응답 HTTP ${SYNC_CODE} (미승인 웹앱은 외부 익명 curl 호출 시 403 HTML 반환)"
  echo "      -> [FALLBACK] gas/Code.gs의 CLOUD_RUN_URL을 직접 갱신하고 clasp push를 시도합니다."
  python3 -c '
import re, sys
path = sys.argv[1]
url = sys.argv[2]
with open(path, "r") as f:
    src = f.read()
updated = re.sub(r"var CLOUD_RUN_URL = \"[^\"]*\";", f"var CLOUD_RUN_URL = \"{url}\";", src, count=1)
with open(path, "w") as f:
    f.write(updated)
' "${SCRIPT_DIR}/gas/Code.gs" "${SERVICE_URL}"
  if command -v clasp >/dev/null 2>&1; then
    (cd "${SCRIPT_DIR}" && clasp push --force)
    echo "[DONE] gas/Code.gs에 Cloud Run URL 반영 및 clasp push 완료."
  else
    echo "[DONE] gas/Code.gs에 Cloud Run URL 반영 완료 (clasp 미설치로 로컬 파일만 갱신)."
  fi
fi
