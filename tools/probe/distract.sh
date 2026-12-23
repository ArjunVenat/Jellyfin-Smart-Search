#!/bin/bash
# Distractor run: 18 extra items (items-distract.yaml), cheap pipeline, outputs *-distract.*
set -o pipefail
cd "$(dirname "$0")"
export PROBE_SET=distract PYTHONIOENCODING=utf-8
D="$(git rev-parse --path-format=absolute --git-common-dir)/../data/probe"
LOG="$D/distract.log"
PY=.venv/Scripts/python.exe
F='flop_counter|HF_TOKEN|FutureWarning|UserWarning|processor_kwargs|output = func|Loading weights|bos_token|eos_token'
step() { local name=$1; shift; local t=$(date +%s); out=$("$@" 2>&1 | grep -vE "$F" | tail -4 | tr '\n' ' '); rc=$?
  echo "$(date '+%F %T') $name ($(( $(date +%s) - t ))s) rc=$rc: $out" >> "$LOG"; return $rc; }
step decode $PY -u probe2.py decode || exit 1
step shots $PY -u probe2.py shots || exit 1
# the GPU is shared: wait for the base-set rerank loop to finish
until grep -q "RERANK LOOP DONE" "$D/phase5.log" 2>/dev/null; do sleep 60; done
step embed $PY -u probe2.py embed --model b16 || exit 1
step subs $PY -u probe.py subs || exit 1
step search2 $PY -u probe2.py search2 || exit 1
for i in $(seq 1 30); do
  step "rerank $i" $PY -u probe2.py rerank --specs rerank-rrf-w2
  grep -q "STOPPED" <<< "$out" || break
  sleep 180
done
step pool $PY -u probe.py pool || exit 1
step report2 $PY -u probe2.py report2 --judge trusted
echo "$(date '+%F %T') DISTRACT DONE" >> "$LOG"
