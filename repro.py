"""Reproduce VictoriaMetrics issue 11935: memory held per distinct regex filter.

Loads one metric with N series told apart by a `tag` label, then sends
/api/v1/export requests whose match[] selectors are distinct
case-insensitive regexes, and prints a CSV row of memory metrics after
every request.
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
    "process_resident_memory_bytes",
    "go_memstats_heap_inuse_bytes",
    'vm_cache_size_bytes{type="storage/regexps"}',
    'vm_cache_entries{type="storage/regexps"}',
    'vm_cache_size_max_bytes{type="storage/regexps"}',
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


def load_series(base, count):
    timestamp_ms = int(time.time() * 1000) - SAMPLE_AGE_MS
    lines = (import_line(i, timestamp_ms) for i in range(count))
    post(f"{base}/api/v1/import", "\n".join(lines).encode())
    post(f"{base}/internal/force_flush", b"")


# --- Sending distinct regexes -----------------------------------------------

def selector(i):
    return f'{{__name__="{METRIC}",tag=~"(?i){tag_value(i)}"}}'


def export_form(selectors):
    fields = [("match[]", s) for s in selectors]
    fields.append(("start", str(int(time.time()) - 3600)))
    return urllib.parse.urlencode(fields).encode()


def export(base, first):
    span = range(first, first + SELECTORS_PER_REQUEST)
    form = export_form(selector(i) for i in span)
    return post(f"{base}/api/v1/export", form)


# --- Sampling memory --------------------------------------------------------

def parse_metrics(text):
    matches = (METRIC_LINE.match(line) for line in text.splitlines())
    return {m.group(1): m.group(2) for m in matches if m}


def sample(base):
    time.sleep(METRICS_CACHE_SECONDS)
    metrics = parse_metrics(get(f"{base}/metrics"))
    return [metrics[name] for name in SAMPLED_METRICS]


def print_row(regexes, exported, values):
    print(",".join([str(regexes), str(exported), *values]), flush=True)


# --- Entry ------------------------------------------------------------------

def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="http://127.0.0.1:18428")
    parser.add_argument("--series", type=int, required=True)
    parser.add_argument("--regexes", type=int, required=True)
    parser.add_argument("--idle", type=int, default=0,
                        help="seconds to wait before one last sample")
    return parser.parse_args(argv)


def drive(base, regexes):
    print_row(0, 0, sample(base))
    for first in range(0, regexes, SELECTORS_PER_REQUEST):
        exported = export(base, first).count(b"\n")
        print_row(first + SELECTORS_PER_REQUEST, exported, sample(base))


def main(argv):
    args = parse_args(argv)
    load_series(args.base, args.series)
    print("regexes,exported,rss,heap_inuse,regexps_cache_bytes,regexps_cache_entries,"
          "regexps_cache_max_bytes", flush=True)
    drive(args.base, args.regexes)
    if args.idle:
        time.sleep(args.idle)
        print_row(f"idle {args.idle}s", 0, sample(args.base))


if __name__ == "__main__":
    main(sys.argv[1:])
