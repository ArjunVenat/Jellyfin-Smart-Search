#!/usr/bin/env bash
# Audio + rerank experiments, then pool, AI judge (new clips), scoring, reports, viewer. Counts/timings only.
cd "$(dirname "$0")"
set -o pipefail
P=.venv/Scripts/python.exe
LOG="$(git rev-parse --path-format=absolute --git-common-dir)/../data/probe/phase4.log"
F='flop_counter|HF_TOKEN|FutureWarning|UserWarning|processor_kwargs|^\s+warn|output = func|Loading weights|bos_token|eos_token'
log() { echo "$(date '+%F %T') $*" | tee -a "$LOG"; }
step() { local t0=$(date +%s) name=$1; shift
  out=$("$@" 2>&1 | grep -vE "$F" | tail -n 2) || { log "FAILED $name: $out"; exit 1; }
  log "$name ($(( $(date +%s) - t0 ))s): $(echo "$out" | tr '\n' ' ' | cut -c1-300)"; }
step audio $P -u probe2.py audio
step soundq $P -u probe2.py soundq
step search2 $P -u probe2.py search2
step rerank $P -u probe2.py rerank
step pool $P -u probe.py pool
for i in $(seq 1 8); do
  t0=$(date +%s); out=$($P -u probe.py aijudge --cut --max-minutes 240 2>&1 | grep -vE "$F" | tail -n 1)
  log "judge pass $i ($(( $(date +%s) - t0 ))s): $(echo "$out" | grep -oE 'judged [0-9]+, skipped [0-9]+ as unneeded, [0-9]+ unparsed|[0-9]+ pooled clips have no AI verdict|STOPPED: [^.]*' | paste -sd ';')"
  echo "$out" | grep -q "STOPPED" || break
  echo "$out" | grep -q "time limit" || { log "cooling down 5 min"; sleep 300; }
done
step kpeval $P -u probe2.py kpeval --write
step kpeval-action $P -u probe2.py kpeval --write --category action,composite
step report2 $P -u probe2.py report2
step report2-combined $P -u probe2.py report2 --judge combined
step viewer $P -u probe2.py viewer
log "PHASE4 DONE"
