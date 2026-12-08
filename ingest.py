"""Measure what -internStringDisableCache=true costs at ingestion.

Each run starts a fresh single-node VictoriaMetrics under a 3 GiB cgroup
memory cap, sends it the same rows from several connections, and prints a CSV
row of time, CPU and peak memory. Runs alternate the cache on and off, so a
change in the machine's speed falls on both. results/ingest.log holds the last
run's server log.

Usage: ingest.py [--runs N] [--scenario NAME] > results/ingest.csv
"""

import argparse
import json
import subprocess
import sys
import tempfile
import time
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple

from repro import get, parse_metrics, post

HERE = Path(__file__).parent
BINARY = HERE / "bin" / "base"
LOG = HERE / "results" / "ingest.log"
ADDRESS = "127.0.0.1:18428"
BASE = f"http://{ADDRESS}"
CONNECTIONS = 4
SERIES_PER_REQUEST = 10_000
# /metrics is served from a cache refreshed at most once a second.
METRICS_CACHE_SECONDS = 1.1
CACHE_FLAGS = {"on": [], "off": ["-internStringDisableCache=true"]}

RELABEL_CONFIG = r"""
- action: drop
  source_labels: [__name__]
  regex: "debug_.*"
- source_labels: [job, host]
  separator: "-"
  regex: "(.+)-(.+)"
  target_label: instance
  replacement: "$2/$1"
- action: labelmap
  regex: "k8s_(.+)"
- action: labeldrop
  regex: "tmp_.*"
"""

STREAM_CONFIG = """
- match: '{__name__=~".+"}'
  interval: 5s
  without: [tag]
  outputs: [total, increase, "quantiles(0.5, 0.99)"]
"""


# --- Rows to send -----------------------------------------------------------

def prometheus_line(i):
    return (
        f'requests_total{{job="api",host="host{i % 500}",k8s_pod="pod{i % 2000}",'
        f'tmp_id="x{i % 50}",path="/v1/{i % 100}",tag="t{i:07d}"}} {i % 97}'
    )


def prometheus_body(span):
    return "\n".join(prometheus_line(i) for i in span).encode()


def datadog_series(i, timestamp):
    return {
        "metric": f"app.requests-{i % 100}.total",
        "points": [[timestamp, i % 97]],
        "host": f"host{i % 500}",
        "tags": [f"pod:pod{i % 2000}", f"tag:t{i:07d}"],
    }


def datadog_body(span):
    timestamp = int(time.time())
    return json.dumps({"series": [datadog_series(i, timestamp) for i in span]}).encode()


def stable_bodies(make_body, requests):
    return [make_body(range(SERIES_PER_REQUEST))] * requests


def churn_bodies(make_body, requests):
    starts = range(0, requests * SERIES_PER_REQUEST, SERIES_PER_REQUEST)
    return [make_body(range(first, first + SERIES_PER_REQUEST)) for first in starts]


# --- Scenarios --------------------------------------------------------------

class Scenario(NamedTuple):
    path: str
    make_body: object
    bodies: object
    requests: int
    flag: str = ""
    config: str = ""


PROMETHEUS = ("/api/v1/import/prometheus", prometheus_body)
DATADOG = ("/datadog/api/v1/series", datadog_body)
RELABEL = ("-relabelConfig", RELABEL_CONFIG)
STREAM = ("-streamAggr.config", STREAM_CONFIG)

SCENARIOS = {
    "plain": Scenario(*PROMETHEUS, stable_bodies, 600),
    "plain-churn": Scenario(*PROMETHEUS, churn_bodies, 50),
    "relabel": Scenario(*PROMETHEUS, stable_bodies, 600, *RELABEL),
    "relabel-churn": Scenario(*PROMETHEUS, churn_bodies, 50, *RELABEL),
    "stream": Scenario(*PROMETHEUS, stable_bodies, 600, *STREAM),
    "datadog": Scenario(*DATADOG, stable_bodies, 300),
}


# --- VictoriaMetrics --------------------------------------------------------

def command(data, flags):
    scope = ["systemd-run", "--user", "--scope", "--quiet", "-p", "MemoryMax=3G", "-p", "MemorySwapMax=0"]
    return [*scope, str(BINARY), f"-storageDataPath={data}/vm", f"-httpListenAddr={ADDRESS}", *flags]


def config_flags(scenario, data):
    if not scenario.flag:
        return []
    path = Path(data) / "config.yml"
    path.write_text(scenario.config)
    return [f"{scenario.flag}={path}"]


def is_ready():
    try:
        return bool(get(f"{BASE}/health"))
    except urllib.error.URLError:
        return False


def wait_ready():
    for _ in range(50):
        if is_ready():
            return
        time.sleep(0.2)
    raise RuntimeError(f"VictoriaMetrics did not start; see {LOG}")


def metrics():
    time.sleep(METRICS_CACHE_SECONDS)
    return parse_metrics(get(f"{BASE}/metrics"))


def rows_added(sampled):
    return int(sampled['vm_rows_added_to_storage_total'])


# --- Measuring --------------------------------------------------------------

def send(url, bodies):
    started = time.perf_counter()
    with ThreadPoolExecutor(CONNECTIONS) as pool:
        list(pool.map(lambda body: post(url, body), bodies))
    return time.perf_counter() - started


def measure(scenario):
    bodies = scenario.bodies(scenario.make_body, scenario.requests)
    before = metrics()
    seconds = send(BASE + scenario.path, bodies)
    post(f"{BASE}/internal/force_flush", b"")
    after = metrics()
    cpu = float(after["process_cpu_seconds_total"]) - float(before["process_cpu_seconds_total"])
    peak = int(after["process_resident_memory_peak_bytes"]) / 1_000_000
    return seconds, cpu, peak, rows_added(after)


def run(scenario, cache):
    with tempfile.TemporaryDirectory() as data:
        flags = [*config_flags(scenario, data), *CACHE_FLAGS[cache]]
        with LOG.open("w") as log, subprocess.Popen(command(data, flags), stdout=log, stderr=log) as server:
            try:
                wait_ready()
                return measure(scenario)
            finally:
                server.terminate()


def print_run(name, cache, number):
    scenario = SCENARIOS[name]
    sent = scenario.requests * SERIES_PER_REQUEST
    seconds, cpu, peak, added = run(scenario, cache)
    print(f"{name},{cache},{number},{sent},{added},{seconds:.3f},{cpu:.2f},{peak:.0f}", flush=True)


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--scenario", choices=SCENARIOS, action="append")
    args = parser.parse_args(argv)
    if is_ready():
        sys.exit(f"ingest.py: {ADDRESS} is already in use")
    print("scenario,cache,run,rows_sent,rows_stored,seconds,cpu_seconds,peak_rss_MB", flush=True)
    for name in args.scenario or SCENARIOS:
        for number in range(1, args.runs + 1):
            for cache in CACHE_FLAGS:
                print_run(name, cache, number)


if __name__ == "__main__":
    main(sys.argv[1:])
