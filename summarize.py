"""Print one row per scenario of results/<label>/: median (min-max) over runs.

Usage: summarize.py <label>…
"""

import csv
import statistics
import sys
from collections import defaultdict
from pathlib import Path

RESULTS = Path(__file__).parent / "results"
MB = 1_000_000


def rows_of(path):
    with path.open() as lines:
        return list(csv.DictReader(lines))


def seconds_of(rows, wanted):
    return [float(row["seconds"]) for row in rows if wanted(row["round"])]


def is_first(label):
    return label == "1"


def is_repeat(label):
    return label.isdigit() and int(label) > 1


def peak_of(out):
    return int(Path(f"{out}.memory").read_text().split()[0]) / MB


def run_of(path):
    out = path.with_suffix("")
    rows = rows_of(path)
    first, last = rows[0], rows[-1]
    repeats = seconds_of(rows, is_repeat)
    return {
        "status": Path(f"{out}.status").read_text().strip(),
        "regexes": int(last["regexes"]),
        "first_s": sum(seconds_of(rows, is_first)),
        "repeat_s": statistics.median(repeats) if repeats else None,
        "cpu_s": float(last["cpu_seconds"]) - float(first["cpu_seconds"]),
        "heap_MB": float(last["heap_inuse"]) / MB,
        "cache_kB": float(last["regexps_cache_bytes"]) / 1000,
        "peak_MB": peak_of(out),
    }


def spread(values):
    known = [value for value in values if value is not None]
    if not known:
        return "-"
    low, mid, high = min(known), statistics.median(known), max(known)
    return f"{mid:.3f} ({low:.3f}-{high:.3f})" if high < 10 else f"{mid:.0f} ({low:.0f}-{high:.0f})"


def cell(runs, field):
    values = [run[field] for run in runs]
    return "/".join(sorted(set(values))) if field == "status" else spread(values)


def summarize(label):
    scenarios = defaultdict(list)
    for path in sorted((RESULTS / label).glob("*.csv")):
        scenarios[path.name.split(".")[0]].append(run_of(path))
    for name, runs in scenarios.items():
        print(" | ".join([label, name, *(cell(runs, field) for field in runs[0])]))


def main(labels):
    print("label | scenario | status | regexes | first_s | repeat_s | cpu_s | heap_MB | cache_kB | peak_MB")
    for label in labels:
        summarize(label)


if __name__ == "__main__":
    main(sys.argv[1:])
