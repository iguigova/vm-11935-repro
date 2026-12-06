#!/usr/bin/env bash
# run.sh — run one scenario of the issue 11935 repro: start a single-node
# VictoriaMetrics under a cgroup memory cap, load series, send distinct regex
# filters, and keep the samples, the log and a heap profile in results/.
#
#   0   the scenario ran to the end
#   1   VictoriaMetrics did not start, or the driver failed (an OOM kill
#       shows in results/<name>.log and the cgroup's memory.events)
#   2   usage error
#
# Usage:
#   run.sh <name> <memory-cap> <series> <regexes> [<victoria-metrics flag>…]
#   e.g. run.sh default 3G 20000 1000
#        run.sh no-intern-cache 3G 20000 1000 -internStringDisableCache=true
#   IDLE=<seconds> takes one more sample after that long with no queries.
set -uo pipefail
case "${1:-}" in -h|--help) awk 'NR > 1 && !/^#/ { exit } NR > 1 { sub(/^# ?/, ""); print }' "$0"; exit 0 ;; esac

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
VM_BIN=$HERE/bin/victoria-metrics
ADDR=127.0.0.1:18428
BASE=http://$ADDR

wait_ready() {  # (no args)
  local _
  for _ in $(seq 1 50); do
    curl -sf "$BASE/health" >/dev/null && return 0
    sleep 0.2
  done
  return 1
}

heap_top() {  # <name>
  curl -sf "$BASE/debug/pprof/heap" -o "$HERE/results/$1.heap.pb.gz" || return 1
  go tool pprof -top -sample_index=inuse_space "$VM_BIN" "$HERE/results/$1.heap.pb.gz" \
    > "$HERE/results/$1.heap-top.txt" 2>/dev/null
}

[[ "$#" -ge 4 ]] || { echo "run.sh: usage: run.sh <name> <memory-cap> <series> <regexes> [flag…]" >&2; exit 2; }
name=$1 cap=$2 series=$3 regexes=$4; shift 4
[[ -x "$VM_BIN" ]] || { echo "run.sh: no binary at $VM_BIN" >&2; exit 1; }
mkdir -p "$HERE/results"
data=$(mktemp -d) || exit 1
vm_pid=""
trap '[[ -n "$vm_pid" ]] && kill "$vm_pid" 2>/dev/null; wait 2>/dev/null; rm -rf "$data"' EXIT

systemd-run --user --scope --quiet -p MemoryMax="$cap" -p MemorySwapMax=0 \
  "$VM_BIN" -storageDataPath="$data" -httpListenAddr="$ADDR" -retentionPeriod=1y "$@" \
  > "$HERE/results/$name.log" 2>&1 &
vm_pid=$!
wait_ready || { echo "run.sh: VictoriaMetrics did not start; see results/$name.log" >&2; exit 1; }

python3 "$HERE/repro.py" --base "$BASE" --series "$series" --regexes "$regexes" \
  --idle "${IDLE:-0}" > "$HERE/results/$name.csv" || { echo "run.sh: driver failed; see results/$name.log" >&2; exit 1; }
heap_top "$name" || { echo "run.sh: no heap profile" >&2; exit 1; }
