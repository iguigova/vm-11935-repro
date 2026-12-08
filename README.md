# vm-11935-repro

The test scripts and raw results behind
[my comment](https://github.com/VictoriaMetrics/VictoriaMetrics/issues/11935#issuecomment-7524870797)
on VictoriaMetrics issue 11935, where every distinct regex filter holds memory
that the regex cache doesn't count. [FINDINGS.md](FINDINGS.md) explains the
mechanism and compares the fixes.

## The patches

Each is one commit on top of v1.158.0. Budget has tests of its own. The others
are experiments for measuring, and two have known defects:

- **Cap** stops removing expired results once a regex reaches its limit.
- **Track** doesn't subtract expired results from a regex's size, so it
  overcounts a regex that stays in use.

No run here is long enough for results to expire, so neither affects the
numbers.

| In the comment | Diff | Results |
|---|---|---|
| v1.158.0 | – | [`results/base`](results/base), [`results/base-again`](results/base-again) (the same scenarios again, without the flags) |
| No cache | [`11935-remove`](https://github.com/VictoriaMetrics/VictoriaMetrics/compare/v1.158.0...iguigova:VictoriaMetrics:11935-remove) | [`results/remove`](results/remove) |
| Cap | [`11935-cap`](https://github.com/VictoriaMetrics/VictoriaMetrics/compare/v1.158.0...iguigova:VictoriaMetrics:11935-cap) | [`results/cap`](results/cap) |
| Track | [`11935-track`](https://github.com/VictoriaMetrics/VictoriaMetrics/compare/v1.158.0...iguigova:VictoriaMetrics:11935-track) | [`results/track`](results/track) |
| Budget | [`11935-budget`](https://github.com/VictoriaMetrics/VictoriaMetrics/compare/v1.158.0...iguigova:VictoriaMetrics:11935-budget) | [`results/budget`](results/budget), [`results/budget`](results/budget), [`results/budget-fixed`](results/budget-fixed), [`results/budget-idle`](results/budget-idle) |

The comment's Budget numbers are in `results/budget`. The linked branch has two
fixes made since, each with its own runs:

- **`budget-fixed`**: at its limit, the patch stopped removing expired results.
  These runs are from a later session, so
  [`results/summary-alternating.txt`](results/summary-alternating.txt) compares
  v1.158.0, `budget` and `budget-fixed` run in turn, five times each. The fix
  changes the medians by 5% or less, and the ranges overlap.
- **`budget-idle`**: one-off regexes could fill the budget and slow repeated
  ones down for about four minutes. At its limit, the patch now drops regexes
  unused for a minute. [FINDINGS.md](FINDINGS.md#one-off-regexes-before-repeated-ones)
  has the numbers. This build is the patch on VictoriaMetrics `419c04760`, 24
  commits after v1.158.0, with the branch's metrics too.

## Where each number comes from

The comment gives medians. [`results/summary.txt`](results/summary.txt) has the
median and range of every scenario:

| In the comment | Scenario | Column |
|---|---|---|
| Survives 2,000 regexes | `oom` | `status` |
| 500 regexes sent once | `size-20000-500` | `first_s`, `heap_MB` |
| 50 cheap regexes, repeated | `churn-simple` | `repeat_s` |
| 50 expensive regexes, repeated | `churn-costly` | `repeat_s` |
| 500 regexes, 1,000 values | `size-1000-500` | `heap_MB` |
| The expiry flag | `flag-expire-1m` | `heap_MB` |
| Repeated queries that fit in the 5% | [`results/summary-fits.txt`](results/summary-fits.txt) | `repeat_s` |
| Ingestion with the cache off | [`results/ingest.csv`](results/ingest.csv) | `cpu_seconds` |

Each run keeps its samples (`.csv`), server log (`.log`), peak memory and
out-of-memory count (`.memory`), and how it ended (`.status`). A finished run
also has its heap profile's top entries (`.heap-top.txt`).

## Run it

It needs Linux with cgroup v2 and a systemd user session, for the 3 GiB memory
limit, plus Go, Python 3 and curl. No Python packages are needed. Port 18428
must be free.

Build v1.158.0 and a patch:

```bash
git clone https://github.com/iguigova/vm-11935-repro
git clone https://github.com/VictoriaMetrics/VictoriaMetrics
cd VictoriaMetrics
git checkout v1.158.0
go build -o ../vm-11935-repro/bin/base ./app/victoria-metrics
git fetch https://github.com/iguigova/VictoriaMetrics 11935-budget
git checkout FETCH_HEAD
go build -o ../vm-11935-repro/bin/budget ./app/victoria-metrics
cd ../vm-11935-repro
```

Run one case, here the one that kills v1.158.0:

```bash
./run.sh bin/base results/try/base-oom.1 "--series 20000 --regexes 2000"
./run.sh bin/budget results/try/budget-oom.1 "--series 20000 --regexes 2000"
cat results/try/*.status    # "died 137" for base, "finished" for budget
```

Run them all, three times each. This overwrites the results here:

```bash
./matrix.sh bin/base base --flags
./matrix.sh bin/budget budget
python3 summarize.py base base-again remove cap track budget budget-fixed budget-idle > results/summary.txt
python3 summarize.py fits > results/summary-fits.txt
python3 summarize.py burst > results/summary-burst.txt
python3 ingest.py > results/ingest.csv
```

## The machine

Intel Core i7-11850H (16 threads), 30 GiB of memory, Linux 7.0, Go 1.27.4,
Python 3.14.4. It's a laptop in normal use, so compare the timings with each
other rather than with another machine's.

## Edges

The workload is synthetic, so it doesn't show how common the problem is. Only
single-node VictoriaMetrics was tested.

## Licence

[MIT](LICENSE)
