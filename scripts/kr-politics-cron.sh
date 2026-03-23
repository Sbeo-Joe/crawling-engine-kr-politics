#!/bin/bash
# ── KR Politics Cron ──────────────────────────────────────────
# 실행: 매일 17:00 KST
#   0 17 * * *  /home/sangjo.kim/sbeo-studio/crawling-engine-kr-politics/scripts/kr-politics-cron.sh
#
# 기존 크론 참고:
#   30 5 * * *  crawling-engine (14:30 KST) — 충돌 없음
#   30 6 * * *  jp-senior       (15:30 KST) — 충돌 없음

# ── 사용자 설정 ────────────────────────────────────────────────
MODEL="claude-sonnet-4-6"

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
LOG_DIR="$PROJECT_DIR/logs"
mkdir -p "$LOG_DIR"
LOG_FILE="$LOG_DIR/kr-politics-$(date +%Y%m%d_%H%M%S).log"

# ── 에러 알림 ──────────────────────────────────────────────────
CRON_SUCCESS=false

send_error_telegram() {
  local MSG="$1"
  local BOT_TOKEN CHAT_ID LOG_TAIL
  BOT_TOKEN=$(grep TELEGRAM_BOT_TOKEN "$PROJECT_DIR/api/.env" 2>/dev/null | cut -d= -f2)
  CHAT_ID=$(grep TELEGRAM_CHAT_ID "$PROJECT_DIR/api/.env" 2>/dev/null | cut -d= -f2)
  [ -z "$BOT_TOKEN" ] || [ -z "$CHAT_ID" ] && return
  LOG_TAIL=$(tail -5 "$LOG_FILE" 2>/dev/null | head -c 500)
  curl -s -X POST "https://api.telegram.org/bot${BOT_TOKEN}/sendMessage" \
    -H "Content-Type: application/json" \
    -d "{\"chat_id\":\"${CHAT_ID}\",\"text\":\"${MSG}\n\n📋 최근 로그:\n${LOG_TAIL}\",\"parse_mode\":\"HTML\"}" > /dev/null 2>&1
}

_on_exit() {
  if [ "$CRON_SUCCESS" != "true" ]; then
    send_error_telegram "❌ SBEO 한국정치 크론 비정상 종료

$(date '+%Y-%m-%d %H:%M')"
  fi
}
trap '_on_exit' EXIT

# ── 7일 이상 된 로그 삭제 ──────────────────────────────────────
find "$LOG_DIR" -name "kr-politics-*.log" -mtime +7 -delete

echo "[$(date '+%Y-%m-%dT%H:%M:%S%z')] === KR Politics blog START ===" | tee -a "$LOG_FILE"

export PATH="/home/sangjo.kim/.local/bin:$PATH"
cd "$PROJECT_DIR"
unset CLAUDECODE

# ── Claude 에이전트 실행 (rate limit 시 세션 resume 재시도) ────
MAX_RETRY=3
CLAUDE_BASE="claude --model $MODEL --tools Bash --permission-mode bypassPermissions --dangerously-skip-permissions"

for attempt in $(seq 1 $MAX_RETRY); do
  echo "[$(date '+%Y-%m-%dT%H:%M:%S%z')] Attempt $attempt/$MAX_RETRY" | tee -a "$LOG_FILE"

  if [ $attempt -eq 1 ]; then
    stdbuf -oL $CLAUDE_BASE --print \
      "한국 보수 정치 뉴스 블로그 포스트 작성 워크플로우를 실행하세요." \
      2>&1 | stdbuf -oL tee -a "$LOG_FILE"
  else
    echo "[$(date '+%Y-%m-%dT%H:%M:%S%z')] Resuming previous session..." | tee -a "$LOG_FILE"
    stdbuf -oL $CLAUDE_BASE --print --continue \
      "이전 작업을 이어서 계속 진행하세요. 완료하지 못한 단계부터 재개하세요." \
      2>&1 | stdbuf -oL tee -a "$LOG_FILE"
  fi

  EXIT_CODE=${PIPESTATUS[0]}

  # 완료 신호 감지
  if grep -q "KR_POLITICS_WORKFLOW_COMPLETE" "$LOG_FILE" 2>/dev/null; then
    echo "[$(date '+%Y-%m-%dT%H:%M:%S%z')] Workflow complete signal detected." | tee -a "$LOG_FILE"
    CRON_SUCCESS=true
    break
  fi

  if [ $EXIT_CODE -eq 0 ]; then
    echo "[$(date '+%Y-%m-%dT%H:%M:%S%z')] Success (exit 0)." | tee -a "$LOG_FILE"
    CRON_SUCCESS=true
    break
  fi

  if grep -qiE "rate.?limit|429|overloaded|too many requests" "$LOG_FILE" 2>/dev/null; then
    if [ $attempt -lt $MAX_RETRY ]; then
      WAIT=120
      echo "[$(date '+%Y-%m-%dT%H:%M:%S%z')] Rate limit detected. Waiting ${WAIT}s..." | tee -a "$LOG_FILE"
      sleep $WAIT
    fi
  elif grep -qiE "401|authentication_error|OAuth token has expired|Failed to authenticate" "$LOG_FILE" 2>/dev/null; then
    echo "[$(date '+%Y-%m-%dT%H:%M:%S%z')] Auth expired. Sending Telegram alert..." | tee -a "$LOG_FILE"
    send_error_telegram "⚠️ SBEO 한국정치 실패

Claude 인증 만료됨. 서버에서 재인증 필요:

  claude auth login

$(date '+%Y-%m-%d %H:%M')"
    CRON_SUCCESS=true
    break
  else
    echo "[$(date '+%Y-%m-%dT%H:%M:%S%z')] Non-rate-limit error (exit $EXIT_CODE). Stopping." | tee -a "$LOG_FILE"
    send_error_telegram "⚠️ SBEO 한국정치 실패

알 수 없는 에러 (exit code: $EXIT_CODE)
$(date '+%Y-%m-%d %H:%M')"
    CRON_SUCCESS=true
    break
  fi
done

echo "[$(date '+%Y-%m-%dT%H:%M:%S%z')] === KR Politics blog END ===" | tee -a "$LOG_FILE"
