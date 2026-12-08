#!/usr/bin/env bash
# matrix.sh — run every scenario of the issue 11935 comparison against one
# VictoriaMetrics binary, three times each, into results/<label>/.
#
# The scenarios, each named for its files:
#   oom         2,000 regexes used once, which the unpatched build dies on
#   size-S-R    R regexes used once over S series; size-20000-500 is the original
#   repeat-*    the same 50 regexes sent 6 times, series unchanged
#   churn-*     the same, with 100 new series before each repeat
#   fits        churn-* with 30 regexes, whose results fit in the budget; these
#               go to results/fits/<label>-*
#   burst       fits with costly regexes, after 500 one-off regexes: right after
#               them (now) and 75 seconds later (later); these go to
#               results/burst/<label>-*
#   flag-*      the original, with one of the interning flags set (--flags)
#   idle        the original, then 270 idle seconds (--flags)
#
#   0   every scenario was run; results/<label>/*.status says how each ended
#   2   usage error
#
# Usage:
#   matrix.sh <binary> <label> [--flags]
#   matrix.sh <binary> <label> --burst     only the burst scenarios
set -uo pipefail
case "${1:-}" in -h|--help) awk 'NR > 1 && !/^#/ { exit } NR > 1 { sub(/^# ?/, ""); print }' "$0"; exit 0 ;; esac

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
RUNS=3
REPEAT="--series 20000 --regexes 50 --rounds 6"
DISTINCT="--series 20000 --regexes 500"
FITS="--series 20000 --regexes 30 --rounds 6 --churn 100"

scenario() {  # <name> "<repro.py arguments>" [<flag>…]
  local name=$1 args=$2 run out; shift 2
  for run in $(seq 1 "$RUNS"); do
    out=$HERE/results/$label/$name.$run
    "$HERE/run.sh" "$bin" "$out" "$args" "$@"
    printf '%s %s.%s: %s\n' "$label" "$name" "$run" "$(cat "$out.status")"
  done
}

sizes() {
  local series regexes
  for series in 1000 5000 20000; do
    for regexes in 10 100 500; do
      scenario "size-$series-$regexes" "--series $series --regexes $regexes"
    done
  done
}

repeats() {
  local pattern
  for pattern in simple costly; do
    scenario "repeat-$pattern" "$REPEAT --pattern $pattern"
    scenario "churn-$pattern" "$REPEAT --pattern $pattern --churn 100"
  done
}

fits() {
  local build=$label label=fits pattern
  for pattern in simple costly; do
    scenario "$build-$pattern" "$FITS --pattern $pattern"
  done
}

burst() {
  local build=$label label=burst
  scenario "$build-now" "$FITS --pattern costly --burst 500"
  scenario "$build-later" "$FITS --pattern costly --burst 500 --pause 75"
}

flags() {
  scenario flag-expire-1m "$DISTINCT" -internStringCacheExpireDuration=1m
  scenario flag-disabled "$DISTINCT" -internStringDisableCache=true
  scenario flag-disabled-churn-simple "$REPEAT --churn 100" -internStringDisableCache=true
  scenario flag-disabled-churn-costly "$REPEAT --churn 100 --pattern costly" -internStringDisableCache=true
  RUNS=1 scenario idle "$DISTINCT --idle 270"
}

[[ "$#" -ge 2 ]] || { echo "matrix.sh: usage: matrix.sh <binary> <label> [--flags|--burst]" >&2; exit 2; }
bin=$1 label=$2
if [[ "${3:-}" == --burst ]]; then burst; exit 0; fi
scenario oom "--series 20000 --regexes 2000"
repeats
sizes
fits
burst
if [[ "${3:-}" == --flags ]]; then flags; fi
