#!/bin/bash
# Rerank with cool-down retries: the reranker stops itself at 85 C; its cache makes each retry resume.
cd "$(dirname "$0")"
LOG="$(git rev-parse --path-format=absolute --git-common-dir)/../data/probe/phase5.log"
for i in $(seq 1 15); do
  out=$(.venv/Scripts/python.exe -u probe2.py rerank "$@" 2>&1 | tail -5)
  echo "$(date '+%F %T') rerank try $i: $(echo $out | tr '\n' ' ')" >> "$LOG"
  echo "$out" | grep -q STOPPED || break
  sleep 180
done
echo "$(date '+%F %T') RERANK LOOP DONE" >> "$LOG"
