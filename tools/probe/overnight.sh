#!/usr/bin/env bash
# Overnight follow-on (throwaway): wait for a running judge, rerun until done, then report + viewer.
# Logs only counts and timings to data/probe/overnight.log.
cd "$(dirname "$0")"
P=.venv/Scripts/python.exe
LOG="$(git rev-parse --path-format=absolute --git-common-dir)/../data/probe/overnight.log"
F='flop_counter|HF_TOKEN|FutureWarning|processor_kwargs|^\s+warn|output = func'
log() { echo "$(date '+%F %T') $*" | tee -a "$LOG"; }
running() { powershell -NoProfile -c "@(Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | ? { \$_.CommandLine -match 'probe.py aijudge' }).Count" | tr -d '\r'; }
log "waiting for the running judge"
while [ "$(running)" != "0" ]; do sleep 60; done
log "judge exited"
for i in $(seq 1 12); do
  t0=$(date +%s)
  out=$($P -u probe.py aijudge --cut --max-minutes 240 2>&1 | grep -vE "$F" | tail -n 1)
  log "judge pass $i ($(( $(date +%s) - t0 ))s): $(echo "$out" | grep -oE 'judged [0-9]+, skipped [0-9]+ as unneeded, [0-9]+ unparsed|[0-9]+ pooled clips have no AI verdict|STOPPED: [^.]*' | paste -sd ';')"
  echo "$out" | grep -q "STOPPED" || break
  echo "$out" | grep -q "time limit" || { log "cooling down 5 min"; sleep 300; }
done
t0=$(date +%s); $P -u probe2.py report2 > /dev/null 2>&1 && log "report2 written ($(( $(date +%s) - t0 ))s)"
t0=$(date +%s); $P -u probe2.py viewer 2>&1 | grep -E "^viewer" | while read -r l; do log "$l ($(( $(date +%s) - t0 ))s)"; done
log "OVERNIGHT DONE"
