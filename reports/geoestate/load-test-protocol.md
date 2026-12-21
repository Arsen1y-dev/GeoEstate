# GeoEstate VPS: safe production capacity measurement (not run by this agent)

Goal: measure the real VPS under user-like read-only API requests while preserving the parser, Airflow, ClickHouse and Qwen. The benchmark `tests/geoestate_read_benchmark.py` runs a temporary local server, useful for regression but **cannot answer production capacity**. Do not copy its `repeats` onto the public service or clear caches/restart containers to obtain an artificial cold measurement.

## 0. Preconditions

- Root coordinator alone performs the test, not parallel agents; no concurrent deployment, backup/restore, Qwen inference batch, training, or parser configuration changes. Source collection continues unchanged.
- Use the authorized Mac with `curl --interface en0 --noproxy '*' --max-time` (do not route via proxy/VPN). Request only the known GeoEstate IP, no marketplace traffic. Run load generator on Mac, not VPS; collect CPU/Mem/I/O observations from VPS via read-only SSH.
- Verify exact endpoint methods and sample stable responses first. Use GET health, existing model-info, a bounded radar page, single city map layer/read, 7-day analytics, and one representative predict/explain POST **only after confirming it is computation-only**. Do not hit reload, data mutation, login brute-force, cache-busting/random queries or full unbounded data. No private data printing, only status, bytes and latency.
- Snapshot 10min baseline or at least one full normal parser cycle: `date -u; free -m; df -h /; cat /proc/pressure/{cpu,memory,io}; vmstat 1 5; docker stats --no-stream; systemctl is-active geoestate-operator geoestate-qwen-local` and per-service cgroup memory.events/swap/current where available. Record actual completed parser-cycle latencies and comparable stage composition from log; note the health, 5xx and latency distributions before stress. Avoid testing if available RAM <3 GiB, disk <10 GiB, sustained swap-out, OOM, or failed monitoring cycle.

## 1. Gradual controlled request window

Run one representative warm request per endpoint first, then fixed mixed sequence. Start 1 concurrent user, <=0.25 req/s overall for 60s; if checks pass, 2 concurrent users <=0.5 req/s for 60s; then 4 concurrent users <=1 req/s for 60s. Each stage has bounded requests and a 5s–20s realistic think-time envelope, no rate bursts; separate expensive analytics/map endpoints so simultaneous cold cache rebuilds never occur at first. Test 2 req/s only if preceding stages are clean and root chooses to extend. Do not jump to 10/100+ users. A request cap (arrival rate) is more important than a semaphore alone.

During each stage, collect count, throughput, p50/p95/max, per-endpoint 5xx/429/timeout breakdown, response bytes; never interpret rejection 422/503 on unsupported Engels forecast as load pressure. Health probe every 10 seconds separately, with small timeout. Probe server PSI/memory/swap and container restart/OOM counts before/during/after. Report only completed samples; ending with 30 requests per stage is exploratory p95, not SLA-grade. For a meaningful performance claim run longer with steady-state resource margin, still bounded by safe limits.

## 2. Immediate stop limits

- Any unexpected timeout or two 5xx; health probe fails; unexpected 429 rate suggests site-side capacity throttling (stop rather than evade).
- Host available RAM <2.5 GiB, new OOM/kill or active swap-out in two samples; Qwen/Airflow/parser cgroup OOM/increase in source errors; disk <10 GiB.
- Sustained 1min CPU pressure avg10 exceeds baseline +10 percentage points or 45% (whichever is higher), I/O PSI avg10 exceeds baseline +3pp or 5%; memory PSI consistently rises. Existing higher baseline = do not begin next stage, not permission to increase load further.
- Health p95 >1s or warmed expensive endpoint p95 >2× measured baseline or >5s; stop and report endpoint-specific behavior. If an endpoint's cold baseline already >5s, handle that separately before mixed test, don't make it acceptable for warm use.
- Any degradation in comparable parser cycle durations >20%, new error/block/silence, container restart, or unexpected service change. A short stress window can't prove cycle health: wait until at least two subsequent complete normal cycles and compare same work type, not a cheap empty-queue cycle to a full one.

On stop: stop generator, do not restart VPS or services, observe recovery (health plus metrics), report last clean stage and reason for stop. No writes or load generation on VPS needed. Do not increase marketplace request rate during capacity work.

## 3. Interpretation

State tested maximum clean request rate, concurrency and workload mix; don't claim absolute capacity or convert this straight into number of users. Example only: if a tested mixture sustains R req/s and a representative user makes U req/s on average, R/U gives a scenario-specific *estimate*, not a verified simultaneous user count. Distinguish cold first analytics request, repeated cache hit, simple browser navigation, API prediction. Confirm current parser new-card/recheck throughput separately. Keep one VPS/no purchase until actual sustained metrics establish bottleneck.
