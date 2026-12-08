"""Reproduce VictoriaMetrics issue 11935: memory held per distinct regex filter.

Loads one metric with N series told apart by a `tag` label, then sends
/api/v1/export requests whose match[] selectors are distinct regexes, and
prints a CSV row of time and memory after every request. --rounds sends the
whole set again; --churn adds series before each repeat, which empties the
cache of whole filter results, so the regexes are matched again.
"""

import argparse
import json
import re
import sys
import time
import urllib.parse
import urllib.request

METRIC = "m"
SELECTORS_PER_REQUEST = 50
# Older than the default -search.latencyOffset, so exports return the rows.
SAMPLE_AGE_MS = 120_000
# /metrics is served from a cache refreshed at most once a second.
METRICS_CACHE_SECONDS = 1.1
SAMPLED_METRICS = (
    "process_cpu_seconds_total",
    "process_resident_memory_bytes",
    "go_memstats_heap_inuse_bytes",
    'vm_cache_size_bytes{type="storage/regexps"}',
    'vm_cache_entries{type="storage/regexps"}',
    'vm_cache_size_max_bytes{type="storage/regexps"}',
)
HEADER = (
    "round,regexes,exported,seconds,cpu_seconds,rss,heap_inuse,"
    "regexps_cache_bytes,regexps_cache_entries,regexps_cache_max_bytes"
)
METRIC_LINE = re.compile(r"^(\S+) (\S+)$")


# --- HTTP -------------------------------------------------------------------

def post(url, body):
    request = urllib.request.Request(url, data=body, method="POST")
    with urllib.request.urlopen(request) as response:
        return response.read()


def get(url):
    with urllib.request.urlopen(url) as response:
        return response.read().decode()


# --- Loading series ---------------------------------------------------------

def tag_value(i):
    return f"t{i:06d}"


def import_line(i, timestamp_ms):
    labels = {"__name__": METRIC, "tag": tag_value(i)}
    row = {"metric": labels, "values": [1], "timestamps": [timestamp_ms]}
    return json.dumps(row)


def load_series(base, span):
    timestamp_ms = int(time.time() * 1000) - SAMPLE_AGE_MS
    lines = (import_line(i, timestamp_ms) for i in span)
    post(f"{base}/api/v1/import", "\n".join(lines).encode())
    post(f"{base}/internal/force_flush", b"")


# --- Sending distinct regexes -----------------------------------------------

def simple_regex(i):
    return f"(?i){tag_value(i)}"


def costly_regex(i):
    # Character classes hold no literal that the index search could test first
    # without running the regex.
    digits = "".join(f"[{digit}x]" for digit in f"{i:06d}")
    return f".*[s-u].*{digits}.*"


PATTERNS = {"simple": simple_regex, "costly": costly_regex}


def selector(pattern, i):
    return f'{{__name__="{METRIC}",tag=~"{PATTERNS[pattern](i)}"}}'


def export_form(selectors):
    fields = [("match[]", s) for s in selectors]
    fields.append(("start", str(int(time.time()) - 3600)))
    return urllib.parse.urlencode(fields).encode()


def batch(regexes, first):
    return range(first, min(first + SELECTORS_PER_REQUEST, regexes))


def export(base, pattern, span):
    form = export_form(selector(pattern, i) for i in span)
    started = time.perf_counter()
    rows = post(f"{base}/api/v1/export", form).count(b"\n")
    return rows, time.perf_counter() - started


# --- Sampling ---------------------------------------------------------------

def parse_metrics(text):
    matches = (METRIC_LINE.match(line) for line in text.splitlines())
    return {m.group(1): m.group(2) for m in matches if m}


def sample(base):
    time.sleep(METRICS_CACHE_SECONDS)
    metrics = parse_metrics(get(f"{base}/metrics"))
    return [metrics[name] for name in SAMPLED_METRICS]


def print_row(base, label, regexes, exported, seconds):
    row = [label, regexes, exported, f"{seconds:.4f}", *sample(base)]
    print(",".join(str(value) for value in row), flush=True)


# --- Entry ------------------------------------------------------------------

def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="http://127.0.0.1:18428")
    parser.add_argument("--series", type=int, required=True)
    parser.add_argument("--regexes", type=int, required=True)
    parser.add_argument("--pattern", choices=PATTERNS, default="simple")
    parser.add_argument("--rounds", type=int, default=1,
                        help="times to send the whole set of regexes")
    parser.add_argument("--churn", type=int, default=0,
                        help="series to add before each repeated round")
    parser.add_argument("--idle", type=int, default=0,
                        help="seconds to wait before one last sample")
    parser.add_argument("--burst", type=int, default=0,
                        help="one-off simple regexes to send before the rounds")
    parser.add_argument("--pause", type=int, default=0,
                        help="seconds to wait between the burst and the rounds")
    return parser.parse_args(argv)


def add_churn(args, number):
    first = args.series + (number - 2) * args.churn
    load_series(args.base, range(first, first + args.churn))


def send_burst(args):
    # The last tag values, so that no round sends the same regexes.
    end = args.series
    for first in range(end - args.burst, end, SELECTORS_PER_REQUEST):
        export(args.base, "simple", batch(end, first))
    time.sleep(args.pause)


def run_round(args, number):
    if args.churn and number > 1:
        add_churn(args, number)
    for first in range(0, args.regexes, SELECTORS_PER_REQUEST):
        span = batch(args.regexes, first)
        rows, seconds = export(args.base, args.pattern, span)
        print_row(args.base, number, span.stop, rows, seconds)


def main(argv):
    args = parse_args(argv)
    load_series(args.base, range(args.series))
    print(HEADER, flush=True)
    print_row(args.base, 0, 0, 0, 0)
    send_burst(args)
    for number in range(1, args.rounds + 1):
        run_round(args, number)
    if args.idle:
        time.sleep(args.idle)
        print_row(args.base, f"idle {args.idle}s", args.regexes, 0, 0)


if __name__ == "__main__":
    main(sys.argv[1:])
