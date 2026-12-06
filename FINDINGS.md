# Issue 11935: memory per distinct regex filter

Measured on single-node VictoriaMetrics built at `6d5ff2488` (the v1.158.0
release cut). `lib/bytesutil` and `lib/storage/tag_filters.go` are unchanged
since v1.157.0. Each run: 20,000 series of one metric, told apart by a `tag`
label; `/api/v1/export` requests of 50 distinct case-insensitive regex
selectors (`{__name__="m",tag=~"(?i)t000123"}`), each regex sent once; a 3 GiB
cgroup memory cap, so `-memory.allowedPercent=60` allows 1.8 GiB. Reproduce
with `run.sh` (header states the scenarios); raw samples are in `results/`.

## The mechanism, at `6d5ff2488`

- A regex filter that cannot be reduced to literals gets a
  `bytesutil.FastStringMatcher` (`lib/storage/tag_filters.go:616`). It stores
  every string it is tested against, cloned, in an unbounded `sync.Map`
  (`lib/bytesutil/fast_string_matcher.go:67-68`).
- The matcher lives in `regexpCache`, whose entry size is
  `8*len(exprOrig) + len(literalSuffix)` (`tag_filters.go:568`). The map is
  not in it, so the cache's limit (5% of allowed memory) never sees it.
- The matcher's caching is switched off by `-internStringDisableCache`
  (`isSkipCache`, `lib/bytesutil/internstring.go:135-136`), and its entries
  expire after `-internStringCacheExpireDuration` (`fast_string_matcher.go:73`).
  Both flags are named for string interning. The expiry runs only inside
  `Match` on the same matcher (`:70`), so a regex used once is never pruned.
- The whole matcher is dropped when `regexpCache` evicts the entry after
  3 minutes without access (`lib/lrucache/lrucache.go:124`).

The heap profile at 500 regexes puts 1,308 MB of 1,333 MB under
`FastStringMatcher.Match` (`sync.Map` nodes 938 MB, the matcher 292 MB,
cloned strings 79 MB), all under `getMetricIDsForTagFilterSlow`.

## Results

| Run | Heap per distinct regex | Heap after 500 regexes | `regexps` cache size reported | After 270 s idle |
|---|---|---|---|---|
| default | 2.92 MB (146 B per tag value) | 1,641 MB | 54,000 B | 9 MB heap, 0 entries |
| `-internStringCacheExpireDuration=1m` | 2.91 MB | 1,635 MB | 54,000 B | 9 MB heap, 0 entries |
| `-internStringDisableCache=true` | 68 KB | 208 MB | 54,000 B | 9 MB heap, 0 entries |

- The cache reports 108 B per regex; the heap grows by 2.92 MB: about
  27,000 times more than the cache accounts for. Its limit was 96.6 MB.
- **OOM:** with defaults, 2,000 distinct regexes sent back to back were
  killed by the 3 GiB cap after about 1,000 regexes, about 30 seconds in
  (`results/default-oom.csv`: heap 2.91 GiB at 1,000; the log ends without
  an error).
- Shortening the expiry does not help when each regex is used once; disabling
  the cache does.
- After the 3-minute idle eviction the heap is freed, but RSS stays at
  1.5 GB until the Go runtime returns the pages.

So the memory is bounded only by (distinct regexes in the last 3 minutes) ×
(tag values each one is matched against) × ~146 B, and nothing in `/metrics`
shows it: every cache metric stays small while the heap grows.

## Fix options

1. **Count the map in the entry's size.** Does not fit `lrucache`: it reads
   `SizeBytes()` once at `PutEntry` (`lrucache.go:172`) and subtracts it again
   on removal (`:181`), when the map is empty and then full, so a size that
   grows would corrupt the running total.
2. **Cap each matcher and charge the cap.** Stop storing new results once a
   matcher holds N strings, and add N × ~146 B to the entry's size, so the 5%
   limit evicts. Bounded by construction; fewer regexes stay cached, which
   needs a benchmark on a regex-heavy workload.
3. **Make it visible.** Export the matchers' entry count or bytes as a cache
   metric, so an operator or support engineer sees where the memory is.
4. **Document the flag** in the troubleshooting guide: many distinct regex
   filters → `-internStringDisableCache=true`.
5. **A flag of its own** for the matcher cache, instead of the interning flags.
