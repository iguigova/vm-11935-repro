# Issue 11935: memory per distinct regex filter

Measured on single-node VictoriaMetrics at `6d5ff2488` (the v1.158.0 release
cut), under a 3 GiB cgroup memory cap with no swap, so
`-memory.allowedPercent=60` allows 1.8 GiB and the regex cache 96.6 MB.
`matrix.sh` runs every scenario three times and `summarize.py` prints the
median and range; figures here are medians. Every run is in `results/`.

The workload is synthetic: one metric whose series differ by a 7-character
`tag` value, and `/api/v1/export` requests of up to 50 regex selectors.

## The mechanism, at `6d5ff2488`

- A regex filter that cannot be reduced to literals gets a
  `bytesutil.FastStringMatcher` (`lib/storage/tag_filters.go:616`). It stores
  every string it is tested against, cloned, in an unbounded `sync.Map`
  (`lib/bytesutil/fast_string_matcher.go:67-68`): about 146 B a string here.
- The matcher lives in `regexpCache`, whose entry size is
  `8*len(exprOrig) + len(literalSuffix)` (`tag_filters.go:568`). The map is not
  in it, so the cache's limit never sees it.
- `-internStringDisableCache` turns the matcher's caching off
  (`lib/bytesutil/internstring.go:135-136`).
  `-internStringCacheExpireDuration` sets its expiry, but expiry runs only
  inside `Match` on the same matcher (`fast_string_matcher.go:70`), so a regex
  used once is never pruned.
- The whole matcher goes when `regexpCache` drops an entry idle for 3 minutes,
  checked about every 53 s (`lib/lrucache/lrucache.go:107,124`).
- Counting the map in `SizeBytes()` alone would corrupt the cache's total:
  `lrucache` adds the size when the entry is put (`:172`), with the map empty,
  and subtracts it on removal (`:181`), with the map full.

## The problem

20,000 series:

| Case | Default | `-internStringDisableCache=true` |
|---|---|---|
| 500 regexes used once: time | 3.2 s | 0.76 s |
| the same: CPU | 10 s | 0.8 s |
| the same: heap | 1,640 MB | 170 MB |
| 50 simple regexes repeated, series added between: time | 0.102 s | 0.086 s |
| 50 costly regexes repeated, series added between: time | 0.107 s | 0.315 s |

- 2,000 distinct regexes get the default build OOM-killed at 1,000, in 6 runs
  of 6, while the cache reports 108 kB.
- `-internStringCacheExpireDuration=1m` changes nothing: 1,640 MB.
- The matcher pays off only for costly regexes that repeat. With unchanged
  series it makes no difference, since whole filter results are cached too.
- Size decides it: 500 regexes reach 128 MB heap over 1,000 series, 497 MB
  over 5,000 and 1,640 MB over 20,000.

## What the flag costs at ingestion

`-internStringDisableCache` turns off every interned-string cache in the
process, and relabeling and the DataDog parser use them too. `ingest.py`, five
runs each, medians, cache on then off (`results/ingest.csv`):

| Ingestion | Time | CPU |
|---|---|---|
| plain, the same series | 0.86 → 0.88 s | 8.1 → 8.1 s |
| plain, new series | 0.38 → 0.36 s | 12.3 → 12.2 s |
| relabeling, the same series | 1.33 → 1.88 s (+41%) | 14.1 → 22.8 s (+61%) |
| relabeling, new series | 0.42 → 0.45 s (+6%) | 15.2 → 16.0 s (+5%) |
| stream aggregation | 1.38 → 1.42 s (+3%) | 17.2 → 18.1 s (+5%) |
| DataDog | 1.29 → 2.62 s (+103%) | 6.2 → 11.7 s (+89%) |

The relabeling rules are one four-rule config; the cost depends on the rules.
Scraping and the Graphite, OpenTelemetry and other parsers were not measured.

## The fixes compared

Rules fixed before measuring: survive the 2,000-regex run; keep repeated
queries within 5% of the default or within its run-to-run range; of those left,
the least code wins. The patches are linked from [README.md](README.md):

| | default | `remove` | `cap` | `track` | `budget` |
|---|---|---|---|---|---|
| 2,000 regexes at 3 GiB | killed | survives | survives | survives | survives |
| heap at the end of it | – | 183 MB | 256 MB | 302 MB | 287 MB |
| 500 regexes used once | 3.2 s | 0.69 s | 1.96 s | 2.63 s | 0.98 s |
| 50 simple, repeated | 0.102 s | 0.078 s | 0.112 s | 0.166 s | 0.099 s |
| 50 costly, repeated | 0.107 s | 0.309 s | 0.250 s | 0.259 s | 0.181 s |
| lines added, without tests | | 2 | 31 | 68 | 82, or 134 with the later fixes and metrics |

- `remove`: no match cache for tag filters.
- `cap`: 10,000 results a regex, charged to the cache up front.
- `track`: real growth charged to the cache, which evicts.
- `budget`: real growth counted against a separate limit, also 5%; at the limit,
  new results are not stored.

**None passes the second rule**, because of the costly repeated case. The 50
regexes there need 146 MB, so any fix that keeps to 96.6 MB slows it. A
follow-up, added after seeing those results, uses 30 regexes, which fit:

| | default | `remove` | `track` | `budget` |
|---|---|---|---|---|
| 30 simple, repeated | 0.060 s | 0.047 s | 0.061 s | 0.061 s |
| 30 costly, repeated | 0.062 s | 0.178 s | 0.063 s | 0.063 s |

In these tests `budget` is the best of the four: it costs nothing below the
limit and degrades least above it.

## One-off regexes before repeated ones

500 regexes used once, then 30 costly ones repeated, which fit in the limit on
their own (`results/summary-burst.txt`):

| | default | `remove` | `cap` | `track` | `budget-fixed` | `budget-idle` |
|---|---|---|---|---|---|---|
| right after | 0.061 s | 0.192 s | 0.142 s | 0.065 s | 0.199 s | 0.203 s |
| 75 seconds later | 0.063 s | 0.185 s | 0.140 s | 0.063 s | 0.200 s | 0.064 s |

The one-off regexes fill the budget, so the repeated ones run uncached until
those are dropped. `budget-fixed` waits for the regex cache to drop them, after
3 idle minutes or more. `budget-idle` drops regexes idle for a minute once the
budget is full. `track` evicts right away, so it does better here, but worse
in the tests above.

A shorter idle time recovers sooner, but must exceed the time between repeats,
or the repeated regexes are dropped too.

Caching a regex from its second use was rejected unbuilt: each query looks its
regex up twice, so the first query would already count as a repeat.
