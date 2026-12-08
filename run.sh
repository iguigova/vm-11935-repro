#!/usr/bin/env bash
# run.sh — run one scenario of the issue 11935 repro: start a single-node
# VictoriaMetrics under a 3 GiB cgroup memory cap with no swap, drive it with
# repro.py, and keep the samples, the log, the peak memory and a heap profile.
#
#   0   the scenario ran to the end
#   1   VictoriaMetrics did not start, or died before the end; <out>.status
#       says which, and <out>.memory holds the peak and the OOM count
#   2   usage error
#
# Usage:
#   run.sh <binary> <out> "<repro.py arguments>" [<victoria-metrics flag>…]
#   e.g. run.sh bin/base results/base/default.1 "--series 20000 --regexes 500"
set -uo pipefail
case "${1:-}" in -h|--help) awk 'NR > 1 && !/^#/ { exit } NR > 1 { sub(/^# ?/, ""); print }' "$0"; exit 0 ;; esac

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
ADDR=127.0.0.1:18428
BASE=http://$ADDR
MEMORY_CAP=3G

wait_ready() {
  local _
  for _ in $(seq 1 50); do
    curl -sf "$BASE/health" >/dev/null && return 0
    sleep 0.2
  done
  return 1
}

cgroup_of() {  # <unit>
  local group
  group=$(systemctl --user show -p ControlGroup --value "$1") || return 1
  [[ -n "$group" ]] && printf '/sys/fs/cgroup%s\n' "$group"
}

# watch_memory — keep the cgroup's latest peak and OOM count on disk, since the
# cgroup disappears with the process.
watch_memory() {  # <cgroup> <file>
  while cat "$1/memory.peak" "$1/memory.events" > "$2.new" 2>/dev/null; do
    mv "$2.new" "$2"
    sleep 0.1
  done
}

heap_top() {  # <binary> <out>
  curl -sf "$BASE/debug/pprof/heap" -o "$2.heap.pb.gz" || return 1
  go tool pprof -top -sample_index=inuse_space "$1" "$2.heap.pb.gz" > "$2.heap-top.txt" 2>/dev/null
}

# end_of — how the VictoriaMetrics that failed the driver ended.
end_of() {  # <pid>
  sleep 0.5
  if kill -0 "$1" 2>/dev/null; then echo "driver failed"; return; fi
  wait "$1"
  echo "died $?"
}

[[ "$#" -ge 3 ]] || { echo 'run.sh: usage: run.sh <binary> <out> "<repro.py arguments>" [flag…]' >&2; exit 2; }
bin=$(realpath "$1") out=$2; read -ra driver <<<"$3"; shift 3
[[ -x "$bin" ]] || { echo "run.sh: no binary at $bin" >&2; exit 2; }
mkdir -p "$(dirname "$out")"
echo "not started" > "$out.status"
curl -sf "$BASE/health" >/dev/null && { echo "run.sh: $ADDR is already in use" >&2; exit 1; }

unit=vm-11935-$$.scope
data=$(mktemp -d) || exit 1
vm_pid="" watch_pid=""
# shellcheck disable=SC2086  # an unset pid is no argument
trap 'kill $vm_pid $watch_pid 2>/dev/null; wait 2>/dev/null; rm -rf "$data" "$out.memory.new"' EXIT

systemd-run --user --scope --quiet --unit="$unit" -p MemoryMax="$MEMORY_CAP" -p MemorySwapMax=0 \
  "$bin" -storageDataPath="$data" -httpListenAddr="$ADDR" -retentionPeriod=1y "$@" > "$out.log" 2>&1 &
vm_pid=$!
wait_ready || { echo "run.sh: VictoriaMetrics did not start; see $out.log" >&2; exit 1; }
group=$(cgroup_of "$unit") || { echo "run.sh: no cgroup for $unit" >&2; exit 1; }
watch_memory "$group" "$out.memory" &
watch_pid=$!

python3 "$HERE/repro.py" --base "$BASE" "${driver[@]}" > "$out.csv" 2> "$out.err" \
  || { end_of "$vm_pid" > "$out.status" 2>/dev/null; exit 1; }
heap_top "$bin" "$out" || { echo "run.sh: no heap profile" >&2; exit 1; }
echo finished > "$out.status"
