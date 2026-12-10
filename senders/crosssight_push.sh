#!/bin/sh
# Send an ETL failure log to CrossSight with curl, for servers without Python 3.
# POSIX sh; needs curl 7.52 or later (for --retry-connrefused). See docs/etl-senders.md.
#
#   CROSSSIGHT_URL=https://crosssight-api.example.com CROSSSIGHT_TOKEN_FILE=/opt/crosssight/token \
#   crosssight_push.sh --log "$PMSessionLogDir/s_m_LOAD_DIM_CUSTOMER.log" --platform powercenter \
#       --environment PROD --folder DW_LOADS --workflow "$PMWorkflowName" \
#       --session s_m_LOAD_DIM_CUSTOMER --run-id "$PMWorkflowRunId"
#
# Waits for the log to stop growing, uses <log>.bin and converts it with infacmd when only a binary
# log exists, sends the head and tail of logs over 9 MB, retries with curl, and always exits 0 unless
# --strict is given, so the ETL run's own status is never changed. The Python sender
# (crosssight_push.py) also keeps undelivered logs for a later resend; this script does not.

set -u

URL=${CROSSSIGHT_URL:-}
TOKEN_FILE=${CROSSSIGHT_TOKEN_FILE:-}
LOG= PLATFORM= ENVIRONMENT= FOLDER= WORKFLOW= SESSION= TASK= MAPPING= RUN_ID= KEY=
MAX_BYTES=9437184 SETTLE=30 STRICT=0 ALLOW_HTTP=0 ATTEMPTS=5 TIMEOUT=180

say() { echo "crosssight_push: $*" >&2; }
finish() { if [ "$STRICT" = 1 ]; then exit "$1"; fi; exit 0; }

while [ $# -gt 0 ]; do
  case "$1" in
    --url) URL=$2; shift ;;
    --token-file) TOKEN_FILE=$2; shift ;;
    --log) LOG=$2; shift ;;
    --platform) PLATFORM=$2; shift ;;
    --environment) ENVIRONMENT=$2; shift ;;
    --folder) FOLDER=$2; shift ;;
    --workflow) WORKFLOW=$2; shift ;;
    --session) SESSION=$2; shift ;;
    --task) TASK=$2; shift ;;
    --mapping) MAPPING=$2; shift ;;
    --run-id) RUN_ID=$2; shift ;;
    --idempotency-key) KEY=$2; shift ;;
    --max-bytes) MAX_BYTES=$2; shift ;;
    --settle-seconds) SETTLE=$2; shift ;;
    --attempts) ATTEMPTS=$2; shift ;;
    --timeout) TIMEOUT=$2; shift ;;
    --strict) STRICT=1 ;;
    --allow-http) ALLOW_HTTP=1 ;;
    *) say "unknown option $1"; finish 2 ;;
  esac
  shift
done

[ -n "$URL" ] || { say "--url or CROSSSIGHT_URL is required"; finish 2; }
case "$URL" in
  https://*) ;;
  *) [ "$ALLOW_HTTP" = 1 ] || { say "the URL must start with https://"; finish 2; } ;;
esac
[ -n "$LOG" ] || { say "--log is required"; finish 2; }

if [ -n "$TOKEN_FILE" ]; then TOKEN=$(tr -d ' \r\n' < "$TOKEN_FILE"); else TOKEN=${CROSSSIGHT_TOKEN:-}; fi
case "$TOKEN" in cs_ing_*) ;; *) say "no ingestion token (CROSSSIGHT_TOKEN or --token-file)"; finish 2 ;; esac

[ -f "$LOG" ] || { [ -f "$LOG.bin" ] && LOG="$LOG.bin"; }
[ -f "$LOG" ] || { say "log file not found: $LOG"; finish 1; }

# Wait (at most SETTLE seconds) until the log has not grown for 3 seconds.
last=-1 same=0 waited=0
while [ "$waited" -lt "$SETTLE" ]; do
  size=$(wc -c < "$LOG" | tr -d ' ')
  if [ "$size" = "$last" ]; then same=$((same + 1)); [ "$same" -ge 3 ] && break; else same=0; last=$size; fi
  sleep 1; waited=$((waited + 1))
done

WORK=$(mktemp -d "${TMPDIR:-/tmp}/crosssight.XXXXXX") || finish 1
trap 'rm -rf "$WORK"' EXIT INT TERM
chmod 700 "$WORK"
SEND="$LOG"

# Binary log (more than 5% NUL bytes in the first 64 KB): convert with infacmd.
nuls=$(head -c 65536 "$LOG" | tr -dc '\000' | wc -c | tr -d ' ')
total=$(head -c 65536 "$LOG" | wc -c | tr -d ' ')
if [ "$total" -gt 0 ] && [ $((nuls * 20)) -gt "$total" ]; then
  INFACMD=${INFACMD:-${INFA_HOME:-}/isp/bin/infacmd.sh}
  if [ -x "$INFACMD" ] && "$INFACMD" isp ConvertLogFile -in "$LOG" -fm text -lo "$WORK/log.txt" >/dev/null 2>&1; then
    SEND="$WORK/log.txt"
  else
    say "binary log and infacmd ConvertLogFile is not available (set INFA_HOME); not sent"
    finish 1
  fi
fi

# Head and tail of a log larger than MAX_BYTES.
size=$(wc -c < "$SEND" | tr -d ' ')
if [ "$size" -gt "$MAX_BYTES" ]; then
  head_bytes=$((MAX_BYTES / 5)); tail_bytes=$((MAX_BYTES - head_bytes - 200))
  { head -c "$head_bytes" "$SEND"
    printf '\n... [crosssight_push: %s bytes omitted from the middle of this log] ...\n' $((size - head_bytes - tail_bytes))
    tail -c "$tail_bytes" "$SEND"; } > "$WORK/trimmed.log"
  SEND="$WORK/trimmed.log"
fi

if [ -z "$KEY" ] && [ -n "$RUN_ID" ]; then
  KEY=$(printf '%s:%s:%s:%s:%s:%s' "$PLATFORM" "$ENVIRONMENT" "$FOLDER" "$WORKFLOW" "${SESSION:-$TASK}" "$RUN_ID" \
        | tr -c 'A-Za-z0-9._:/@=+-' '_' | cut -c1-200)
fi

# The token goes to curl through a header file, so it never appears in the process list.
printf 'Authorization: Bearer %s\n' "$TOKEN" > "$WORK/headers"
[ -n "$KEY" ] && printf 'Idempotency-Key: %s\n' "$KEY" >> "$WORK/headers"

NAME=$(basename "$LOG" .bin | tr -c 'A-Za-z0-9._-' '_')
case "$NAME" in *.log|*.txt|*.out|*.err|*.trc) ;; *) NAME="$NAME.log" ;; esac

code=$(curl -sS -o "$WORK/answer" -w '%{http_code}' --max-time "$TIMEOUT" \
  --retry "$ATTEMPTS" --retry-delay 15 --retry-connrefused --retry-max-time 900 \
  -H @"$WORK/headers" -H "User-Agent: crosssight-push-sh/1.0" \
  -F "file=@$SEND;filename=$NAME;type=text/plain" \
  --form-string "platform=$PLATFORM" --form-string "environment=$ENVIRONMENT" \
  --form-string "folder=$FOLDER" --form-string "workflow=$WORKFLOW" --form-string "session=$SESSION" \
  --form-string "task=$TASK" --form-string "mapping=$MAPPING" --form-string "run_id=$RUN_ID" \
  "${URL%/}/api/ingest/v1/logs")

case "$code" in
  200|202) say "delivered (HTTP $code): $(head -c 400 "$WORK/answer")"; finish 0 ;;
  *) say "not delivered (HTTP $code): $(head -c 400 "$WORK/answer" 2>/dev/null)"; finish 1 ;;
esac
