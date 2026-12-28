# `sbml` vs `docker` executable formats — what the second format buys

What the `sbml` executable format (`documentation/v4/executable-formats.md`) actually costs and
saves against the `docker` format, measured for the **same science** on one host. Companion to
`RESULTS_GUIDE.md`, which covers the platform-level load sweeps; this covers the component where
the format difference lives.

Produced by `benchmarks/format_compare.py`. Raw numbers:

| folder | what it is |
|---|---|
| `results/format_compare/fc_20261224T182011Z/` | **the run every number below comes from** (`latest` points here) |
| `results/format_compare/spotcheck/` | a small corroboration run against a later `sbml_utils.py` — see "Honest reading" |

Regenerate:

```bash
# everything (~55 min on this host, dominated by the glimepiride warm sweep)
/tmp/sbmlvenv/bin/python benchmarks/format_compare.py --build-image \
  --cold-runs 15 --warm-runs 200 --docker-runs 50 --floor-runs 50 \
  --conc-runs 300 --conc-docker-runs 32 --concurrency-levels 1,2,4,8 --mem-repeats 3

# add one phase to a finished run without repeating the rest
/tmp/sbmlvenv/bin/python benchmarks/format_compare.py --phases bind \
  --merge-into fc_20261224T182011Z
```

The interpreter must have libroadrunner and the docker SDK; `/tmp/sbmlvenv/bin/python` is the one
used here. `--phases equivalence,sbml,bind,memory` needs no Docker daemon.

---

## The matched pair (why this is an A/B and not a comparison of two models)

A speed ratio between an SBML model and an unrelated Julia model measures the models. So one model
was packaged **both ways**: `benchmarks/format_compare_image/` builds a thin Docker executable that
carries the ICG document (König 2021), the platform's own
`code/executable_runners/sbml_utils.py`, and the *same libroadrunner build* — the venv is copied
into the image rather than pip-installed, so the two arms cannot differ in solver version. It reads
`/data/input.json` and writes `/data/output.json` like any docker executable, and it is driven
through the real `docker_utils._run_container`, not a shell-out.

The pair was checked before any timing was believed:

| Check | Result |
|---|---|
| all 5 models, sbml path vs `hdt-test-models/sbml_models/reference/` fixtures | OK at the fixtures' own tolerance (1e-4 relative) |
| matched pair, docker arm vs sbml arm, 7 ICG cases | **bit-identical**, every scalar and every series point |

One fixture case is **not** in any number below. At the time of the run, ICG's `defaults_only` case —
which supplies only `sex` — was refused by the runner: `resolve_derived` evaluated the manifest's
`0.5 * body_weight` against the request inputs, where a *defaulted* parameter's input is absent
(`ExpressionError: unknown name 'body_weight'`). The other 7 ICG cases were used; the refusal is
recorded in `results.json` under `fixture_cases`, so which cases a number rests on is never a guess.
**That case has since been fixed** in `sbml_utils.py` (all 8 run as of sha256 `24b945f5…`), which is
visible in the `spotcheck` folder. The ICG numbers below were not re-taken for it: one extra case out
of eight changes the input rotation, not the per-run cost, and re-running would have cost the
50-minute glimepiride sweep for no change in any conclusion.

---

## Hardware and software

Single host, no network between the parts, everything on one Docker daemon.

| | |
|---|---|
| Kernel / arch | `Linux 6.18.44-fc-v5705-x86_64-with-glibc2.39`, x86_64 |
| CPUs | **4** |
| RAM | 16,473,148 kB (15.7 GiB) |
| Python | 3.13.18 (`/tmp/sbmlvenv/bin/python`) |
| libroadrunner | 2.12.0 |
| Docker | server 29.10.2, storage driver **overlayfs**, SDK 7.2.0 |
| `sbml_utils.py` | sha256 `7fc66dbb…`, mtime 2026-12-24T18:18:24Z |
| `docker_utils.py` | sha256 `82f566d4…` |
| Matched-pair image | `hdt-bench/icg-sbml-docker:1.0.0`, 466 MB, builds in ~11 s (cached venv layer: 0.4 s) |

The runner source hashes are in the result file on purpose: `sbml_utils.py` was being edited in this
working tree *while* these measurements ran (the Rust-port thread owns it), and a number here is only
meaningful against the version it was taken on. The bind figures in particular are a property of a
specific `_bind` implementation.

---

## 1. Per-run cost by format

### The docker arm, end to end (ICG matched pair, n=50)

Driven through `docker_utils._run_container`, de-lumped into the `stage_timings` keys of §5.1.
Image already present locally, so `image_pull_ms` is 0 throughout — this is the **warm-host** case,
the most favourable one for the docker format.

| stage | median (ms) | p95 | min | max |
|---|---|---|---|---|
| `image_check_ms` | 24.0 | 29.0 | 20 | 30 |
| `image_pull_ms` | 0.0 | 0.0 | 0 | 0 |
| `create_ms` | 29.0 | 35.0 | 24 | 41 |
| `io_put_ms` (tar in) | 6.0 | 8.0 | 5 | 19 |
| `start_ms` | 101.5 | 123.0 | 88 | 126 |
| `exec_ms` (container wall) | 410.0 | 471.0 | 373 | 497 |
| `io_get_ms` (tar out) | 5.0 | 7.0 | 4 | 8 |
| **total measured around the call** | **596.6** | **688.4** | **545.4** | **695.4** |

The stages sum to 575.5 ms; the remaining ~21 ms is SDK and socket work the stages do not name.

`exec_ms` is a container's whole wall time, so it was opened up from the inside. The entrypoint
reports its own breakdown on stderr; because `_run_container` destroys the container before its logs
can be read, these 20 samples come from a **separate set of invocations of the same image** and must
not be added to the table above:

| in-container (n=20) | median (ms) | p95 | min | max |
|---|---|---|---|---|
| `import sbml_utils` (pulls in roadrunner) | 47.5 | 60.1 | 44.3 | 62.5 |
| `run_sbml` total | 162.5 | 190.3 | 156.5 | 191.8 |
| of which: RoadRunner compile | 159.5 | 186.0 | 153.0 | 187.0 |
| cache hit | 0 in all 20 | | | |

So of 596.6 ms, roughly 200 ms is Python interpreter startup and teardown inside the image, 47 ms is
importing roadrunner, 160 ms is recompiling the same document for the 50th time, and **~1.3 ms is the
integration anybody wanted**.

### The container-lifecycle floor (n=50)

`alpine:3.19` running `sh -c 'echo {} > /data/output.json'` through the same `_run_container` — the
format-independent part, what every docker executable pays before its own code starts, in any
language.

| stage | median (ms) | p95 | min | max |
|---|---|---|---|---|
| `image_check_ms` | 26.0 | 30.0 | 21 | 30 |
| `create_ms` | 29.5 | 34.0 | 24 | 35 |
| `io_put_ms` | 6.0 | 8.0 | 4 | 18 |
| `start_ms` | 98.5 | 118.0 | 87 | 141 |
| `exec_ms` | 98.5 | 119.0 | 80 | 143 |
| `io_get_ms` | 4.0 | 5.0 | 3 | 6 |
| **total** | **281.3** | **312.3** | **257.5** | **340.5** |

**281 ms is the floor.** No docker executable on this host beats it, and a model that integrates in
1.3 ms spends 99.5 % of even that floor getting to the integrator (0.22 % of the measured 596.6 ms
matched-pair run is the integration).

### The sbml arm, per model

Cold = a **fresh process per sample** (not a cache clear in a warm one: a second compile in a live
process reuses the loaded libroadrunner, its LLVM and a hot page cache, which is not what a new
runner replica pays). Warm = cache hit, cycling the fixture's clinically distinct patients so no two
samples are the same arithmetic.

| model | document | compile, cold (ms) med / p95 / min–max, n=15 | warm run (ms) med / p95 / min–max, n=200 | warm = bind + integrate + read |
|---|---|---|---|---|
| `icg-liver-function` | 169 kB | 52.0 / 75.0 / 45–75 | **1.73** / 1.97 / 1.63–2.60 | 0.13 + 1.32 + 0.19 |
| `dextromethorphan-cyp2d6` | 308 kB | 152.0 / 183.0 / 137–183 | **3.61** / 5.50 / 3.48–5.65 | 0.16 + 3.07 + 0.27 |
| `pravastatin-pbpk` | 248 kB | 100.0 / 116.0 / 99–116 | **128.76** / 183.65 / 118.98–246.53 | **124.32** + 3.64 + 0.41 |
| `simvastatin-pbpk` | 370 kB | 171.0 / 219.0 / 148–219 | **220.68** / 228.43 / 150.17–236.95 | **213.73** + 5.45 + 0.48 |
| `glimepiride-pbpk` | 2.70 MB | 1576.0 / 2028.0 / 1268–2028 | **7355.24** / 8231.14 / 5258.85–9571.90 | **7348.14** + 5.69 + 0.50 |

(`roadrunner` import, paid once per process: 63–108 ms median depending on the sample, n=15 each.)

The fixtures' own `timings_reference` block claims 0.47–3.23 ms per simulate and 16.6–610.8 ms per
compile. The **integrate** column above agrees with it (1.3–5.7 ms). The compiles here are 2–3× the
fixtures' (52 vs 16.6 ms for ICG, 1576 vs 610.8 for glimepiride) — a different host, and the
fixtures' `n_compile` is 5. The warm *totals* for the three PBPK models do not agree with anything in
that block, because that block times a simulate and these models' per-run cost is not the simulate.

---

## 2. The finding the de-lumping produced: `apply: "initial"` dominates

> **This section measures the runner as it was when the run was taken, and the cost it found has
> since been fixed** — see the [addendum](#addendum--the-initial-value-cost-after-the-fix) at the end.
> The analysis below is kept as it stands because it is what located the cost.

The whole point of reporting stages instead of a ratio. For three of five models the warm cost is
**not** the integration — it is the parameter bind, by one to three orders of magnitude. Taking
`_bind` apart one roadrunner call at a time, on an already-compiled instance (a **component
micro-benchmark**, issuing the calls `_bind` issues in the order it issues them, *not* a run through
`run_sbml` — read it alongside the table above, do not add it to it):

| model | `apply: "initial"` targets | `resetAll()` ms | `init(x)` write, **per call** (ms) med / p95, n | `reset()` ms | direct write ms | init writes per run |
|---|---|---|---|---|---|---|
| `icg-liver-function` | — | 0.008 | — | 0.005 | 0.002 | 0 |
| `dextromethorphan-cyp2d6` | — | 0.066 | — | 0.025 | 0.002 | 0 |
| `pravastatin-pbpk` | `BW`, `f_cirrhosis` | 0.063 | **58.78** / 73.45, n=60 | 0.059 | 0.003 | 2 → 117.6 ms |
| `simvastatin-pbpk` | `BW` | 0.249 | **154.50** / 185.33, n=30 | 0.187 | 0.003 | 1 → 154.5 ms |
| `glimepiride-pbpk` | `BW`, `CP_severity`, `f_renal_function` | 1.037 | **1960.46** / 2562.18, n=90 | 0.232 | 0.023 | 3 → 5881.4 ms |

(n=30 bind sequences per model; `init_write_ms` has n = 30 × targets.)

Everything in a bind except the `init(...)` writes is free — `resetAll`, `reset` and every direct
`setValue` together are under 1.3 ms even for the 2.7 MB model. The `init(...)` writes are the
entire cost, and they are **not optional**: `_bind`'s docstring says why (roadrunner 2.12 recomputes
the document's `InitialAssignment`s on that write, which is how body weight reaches body surface
area, the organ volumes and the blood flows), and the equivalence gate confirms it — these models
only reproduce their reference outputs with those writes in place.

So the format's advertised "~1–4 ms per run from an in-process cache" holds **exactly for the models
with no `apply: "initial"` parameters**, and for the others the per-run cost is set by how many
initial-assignment recomputations the manifest asks for and how large the document's assignment graph
is. This is the single biggest lever on the format's value, it is a roadrunner property rather than a
platform one, and it is where a Rust re-implementation should look first — the per-call cost of
`init(x)` is where glimepiride's 7.3 s lives, not in the integrator.

---

## 3. Break-even: how many runs before the cached format wins

n runs cost `compile + n × warm` as an sbml executable and `n × docker` as a docker executable (a
fresh container is a fresh process, so it recompiles every time). sbml is first cheaper at
`ceil(compile / (docker − warm))`. Because the compile is paid once **per process per document**,
that n is per *runner-replica lifetime*, not per workflow — a replica that lives for an hour pays it
once.

Three docker arms, and the labelling matters:

* **measured, end-to-end** — only exists for ICG, the one model packaged both ways.
* **composed** — `lifecycle floor + roadrunner import + cold compile + warm run`, four measured
  parts assembled into what the same model *would* cost as a docker executable. For ICG it can be
  checked against the measured arm (407 ms composed vs 597 ms measured — the composition
  **under**-states the real cost by ~190 ms, the Python interpreter boot inside a 466 MB image that
  the floor's `sh` does not pay), so treat every composed figure as a conservative lower bound on the
  docker side and therefore a conservative figure for sbml's advantage.
* **floor only** — deliberately unfair to sbml: a docker executable whose own code is free. It
  answers "would the format still win if the container were the only cost?"

| model | warm (ms) | compile (ms) | docker, measured | docker, composed | steady-state speed-up vs composed | break-even vs composed | break-even vs floor only |
|---|---|---|---|---|---|---|---|
| `icg-liver-function` | 1.73 | 52.0 | **596.6** | 407.1 | **236×** (measured: **345×**) | **1 run** | 1 run |
| `dextromethorphan-cyp2d6` | 3.61 | 152.0 | — | 499.8 | 139× | **1 run** | 1 run |
| `pravastatin-pbpk` | 128.76 | 100.0 | — | 573.3 | 4.5× | **1 run** | 1 run |
| `simvastatin-pbpk` | 220.68 | 171.0 | — | 780.7 | 3.5× | **1 run** | 3 runs |
| `glimepiride-pbpk` | 7355.24 | 1576.0 | — | 9299.8 | 1.3× | **1 run** | **never** |

**Break-even is one run for every packaged model.** That is not a rounding artefact and it is worth
saying plainly: the compile a cached runner pays once is always cheaper than the container lifecycle
a single docker run pays, so there is no "warm-up period" to amortise — the format is ahead from the
first request, and the cache then widens the gap for the rest of the replica's life.

The `never` in the last column is the honest counterweight. Glimepiride's own per-run bind (7.3 s)
costs 26× a whole empty container lifecycle (281 ms), so if its model code were free the docker format
would win. It is not free — a glimepiride docker executable pays that same 7.3 s bind *plus* 1.6 s of
compile *plus* the container — which is why the composed column still shows sbml ahead, at a much less
impressive 1.3×. **The format's advantage is large where the model is cheap and small where the model
is expensive**, which is the opposite of how a caching argument is usually sold.

---

## 4. Concurrency — what each format hits first

Several runs in flight on this 4-core host. ICG throughout.

### sbml, threads sharing one process's cache (n=300 runs per level)

| in flight | throughput (runs/s) | latency median (ms) | p95 | max |
|---|---|---|---|---|
| 1 | **503.0** | 1.82 | 2.85 | 3.12 |
| 2 | 448.0 | 4.16 | 5.91 | 7.22 |
| 4 | 432.9 | 8.75 | 11.69 | 12.76 |
| 8 | **470.9** | 16.58 | 18.36 | 22.38 |

**Throughput is flat and latency is linear in the in-flight count** — the signature of complete
serialisation. The limit is not the CPU: `sbml_utils` holds `_RUN_LOCK` across bind → integrate →
read, by design (a RoadRunner instance owns mutable model state and is not thread-safe, so two
concurrent runs in one instance would mix their parameter sets), and the GIL would bound it even
without the lock. **Adding threads to an sbml runner buys nothing.** Three of the four levels sit
within ±8 % of each other, which is measurement noise on a 4-core box, not a trend.

### sbml, separate processes, each with its own compiled instance (n=300 per level)

| workers | throughput (runs/s) | × of 1 worker | latency median (ms) | p95 |
|---|---|---|---|---|
| 1 | 523.6 | 1.00 | 1.73 | 2.57 |
| 2 | 852.6 | 1.63 | 2.13 | 3.01 |
| 4 | **1419.3** | **2.71** | 2.65 | 3.04 |
| 8 | 1357.1 | 2.59 | 2.95 | 10.99 |

This is how the format actually scales: **one cache per replica**. It tracks cores to 4 (2.71× on 4
CPUs, 68 % of linear) and then stops — 8 workers on 4 cores is slightly worse than 4, and its p95
latency is 3.6× its median. **The sbml path's ceiling is the core count, reachable only with
processes, one compiled cache per process.**

### docker, several containers in flight against one daemon (n=32 per level)

| in flight | throughput (runs/s) | × of 1 | latency median (ms) | p95 |
|---|---|---|---|---|
| 1 | 1.625 | 1.00 | 610.1 | 710.9 |
| 2 | 3.103 | 1.91 | 637.6 | 730.9 |
| 4 | 4.572 | 2.81 | 860.1 | 1012.1 |
| 8 | **5.349** | 3.29 | **1444.6** | 1673.9 |

The docker path scales almost ideally to 2, bends at 4, and the last doubling (4 → 8) buys 17 % more
throughput while latency grows 1.7× (2.4× over the single-flight case). **The limit is the daemon plus the 4 cores it schedules
containers onto**: beyond ~4 in flight the queue is inside dockerd, not in the models.

**Side by side, at their best on this host: 5.3 docker runs/s against 1419 sbml runs/s — 265×.**
Both ceilings are *this host's*; see the honest reading below.

---

## 5. Memory — the real cost of the format

An in-process cache of compiled models costs RSS per runner replica. Measured in a child process
(`/proc/self/status` VmRSS), with `SBML_CACHE_SIZE=64` so nothing is evicted mid-measurement.

Baseline RSS after importing roadrunner, before any model: **52,064 kB** median (n=15, 52,036–52,148)
— i.e. ~51 MB is the price of the *library*, before a single document.

| model | isolated: one model in a fresh process (kB) med / min–max, n=3 | cumulative: its delta when added to a cache that already holds the ones above (kB), n=3 |
|---|---|---|
| `icg-liver-function` | 25,808 / 25,788–25,828 | 25,836 |
| `dextromethorphan-cyp2d6` | 39,104 / 39,076–39,200 | 18,128 |
| `pravastatin-pbpk` | 33,996 / 33,956–34,016 | 5,804 |
| `simvastatin-pbpk` | 42,560 / 42,552–42,572 | 17,716 |
| `glimepiride-pbpk` | 135,148 / 135,140–135,176 | 106,460 |

Both columns are needed. The isolated column is a model's own footprint; the cumulative column is
what a replica actually pays for the *next* model, and it is much smaller because the allocator
reuses what earlier compiles left behind — pravastatin costs 34 MB alone and 5.8 MB as the third
entry. **The deltas do not add; the total is the number to quote.**

**A full cache of these five models: 232,132 kB RSS median (n=3, 231,788–233,728), peak 345,080 kB.**
That is ~227 MB resident per runner replica, of which ~51 MB is roadrunner itself and ~175 MB is the
five compiled models. The peak is 1.5× the final, so a replica needs headroom for the compile, not
just for the cache.

**What a cache of 8 means:** it could not be measured. Only five distinct documents are packaged, so
a cache of 8 (the `SBML_CACHE_SIZE` default) cannot be filled with 8 different models here, and
re-inserting the same document is the same cache entry. What can be said from measurements: five
models already cost 227 MB resident, and ICG — the *smallest* packaged document — costs 25 MB of it.
Arithmetic (not measurement) over the measured cumulative deltas puts eight glimepiride-sized
documents at ~0.9 GB and eight ICG-sized ones at ~0.25 GB. The honest statement for capacity planning
is the measured one: **budget ~230 MB per runner replica for a five-model cache on this build, and
re-measure before raising `SBML_CACHE_SIZE`, because one 2.7 MB document costs more resident memory
than the other four put together.**

---

## Honest reading — what these numbers are not

* **Single host, one daemon, no network.** Every container, every runner process and the Docker
  daemon share 4 cores and one kernel. The concurrency ceilings (5.3 docker runs/s, 1419 sbml runs/s)
  are *this box's*, exactly as `RESULTS_GUIDE.md` says of the scaling sweeps. Nothing here says what
  either format does across hosts, and the docker format's real-world cost is **higher** than measured
  here, not lower: a registry pull is 0 ms in every sample above because the image was already local.
* **The warm numbers are warm by construction.** The sbml per-run figures assume the compiled model
  is in the cache. A replica restart, an eviction, or a 9th distinct model against an 8-slot cache
  puts the compile back on the request path: 52 ms for ICG, 1.6 s for glimepiride. The break-even
  table is how to reason about that, and the answer is still "one run".
* **Composed vs measured.** Only the ICG row's `docker, measured` column and the lifecycle floor are
  end-to-end container measurements. Every other docker figure is **composed** from four separately
  measured parts, and the ICG cross-check shows the composition under-states the real docker cost by
  ~190 ms. Composed figures therefore understate sbml's advantage; they are not interchangeable with
  measured ones and are labelled in both the table and `results.json` (`"kind": "composed"`).
* **The in-container breakdown is a different set of containers** from the stage table, for the
  reason given in §1. Do not add the two.
* **The bind decomposition is a component micro-benchmark**, issuing roadrunner calls directly rather
  than running `run_sbml`. It attributes a cost to a roadrunner operation, not to a platform stage.
* **No full-stack run was attempted.** Postgres + RabbitMQ + the whole compose file was deliberately
  not brought up: `start_demo.sh --clean` purges the shared database and queue, and another thread
  was actively working in this same tree while these measurements ran. The format difference is a
  per-step cost and lives entirely at the component level measured here; what a full-stack run would
  add is queue wait and orchestrator latency, which are identical for both formats by construction
  (§2 of the format spec: the queue protocol is byte-identical). That claim is from the spec, not from
  a measurement.
* **n and spread are on every number.** Nothing here is a mean of three; where n < 20 the "p95" is the
  maximum and `results.json` marks it `p95_is_max: true`.
* **One ICG fixture case is excluded** (`defaults_only`, see above) because the runner in this working
  tree cannot execute it.
* **`sbml_utils.py` moved during the measurement window**, because the Rust-port thread owns that file
  and was editing it in this same working tree. The hashes pin what ran: §1/§3/§4/§5 are
  sha256 `7fc66dbb…` (mtime 18:18Z), §2's bind decomposition is `24b945f5…` (18:36Z), and
  `results.json` records a `host` block per merge so every number traces to its own version. The §2
  bind figures especially are a property of a specific `_bind`.
* **A corroboration run exists** (`results/format_compare/spotcheck/`, `--cold-runs 5 --warm-runs 30
  --bind-runs 10`, two models, against a still later `sbml_utils.py`): ICG warm 2.35 ms vs 1.73,
  pravastatin warm 150.6 ms vs 128.8, pravastatin `init(x)` 137.4 ms vs 117.6, ICG compile 44 vs 52.
  Everything is within the spread of the main run's own samples and no conclusion moves, but the run
  is small (n=30 warm, n=5 cold) and is a sanity check, **not** a replacement for the table above.

---

## Practical guidance — which format for which model

**Make it an `sbml` executable when:**

* it is an ODE/SBML model that simulates (no fit loop, no optimiser), and
* it will be re-run constantly with different parameters — the digital-twin regime, where the same
  handful of models serve every patient. Break-even is **1 run**, so there is no volume threshold to
  clear.
* Expect ~2–4 ms per run (ICG, dextromethorphan) if the manifest has **no `apply: "initial"`
  parameters**, and 0.1–7 s if it has them — check that before promising a latency.

**Keep it a `docker` executable when:**

* it cannot be expressed as SBML — the EDES Julia estimator, anything with a fit loop, any non-ODE
  code. §7 of the format spec lists what is deliberately out of scope, and a model needing a
  series-valued driving input is still on that list.
* it runs rarely and is large. Glimepiride cached costs 106 MB of a replica's RSS *permanently* for a
  1.3× per-run win; a model used once a day is cheaper as an image that goes away afterwards.

**Design notes that follow from the measurements, not from the spec:**

* **Scale sbml runners with processes, never threads.** One compiled cache per process; threads buy
  exactly nothing (§4) and the lock that makes them useless is there for correctness.
* **Treat `apply: "initial"` as a cost declaration, not a detail.** Each such target costs one
  initial-assignment recomputation per run — 59 ms (pravastatin), 155 ms (simvastatin), 1960 ms
  (glimepiride) *per target*. A manifest that binds three of them on a 2.7 MB document has chosen a
  7-second model. Where a covariate can be a `direct` parameter instead, it is ~0.003 ms.
* **Size runner replicas for the cache, not for the code.** ~51 MB for roadrunner plus the models,
  and a compile peak 1.5× the steady state.
* **`SBML_CACHE_SIZE=8` is not free and was not measured at 8.** Five models is 227 MB here.

---

## Addendum — the initial-value cost after the fix

§2 found that an `apply: "initial"` parameter costs 59 ms (pravastatin), 155 ms (simvastatin) or
1960 ms (glimepiride) *per target per run*, so a warm glimepiride run cost ~7.3 s against a 5.7 ms
integration. That has since been addressed in `code/executable_runners/sbml_utils.py` (commit
`a9b41db`), after this run was taken.

What the cost turned out to be: `setValue("init(X)", v)` is not a write in libroadrunner 2.12 but a
full `regenerateModel(forceRegenerate=True)` — the document is re-read and the model re-JITted
through LLVM — and it was paid unconditionally, for a value the model already held as readily as for
a new one. Reading the same value back costs ~5 µs. Two changes follow from that asymmetry: the
binder reads `init(<target>)` and skips a write that would change nothing, and a cached document may
hold more than one compiled instance, each pinned to a resolved initial-parameter vector
(`SBML_INIT_VARIANTS`, default 2), so alternating patients find an instance already in the right
state. `MUTABLE_INITIAL_CONDITIONS`, `VALIDATION_IN_REGENERATION=False`, the LLJIT optimisation level
and thread count, the MCJIT backend and disabling the LLVM symbol cache were each measured against
the real glimepiride document; none avoids or materially shrinks the pass.

Warm run, median of 20, same host, **measured during that work rather than by this harness** — these
numbers have not been reproduced by a `format_compare.py` run, which is why they are quoted here
rather than written into the tables above:

| model | repeated patient | two alternating patients |
|---|---|---|
| glimepiride-pbpk | 5982 → **8.0 ms** | 4769 → **5.7 ms** |
| pravastatin-pbpk | 143 → **5.1 ms** | 76 → **5.8 ms** |
| simvastatin-pbpk | 205 → **5.0 ms** | — |

The 34 reference-fixture cases and the cross-run leak test stay green at 1, 2 and 4 variants.

What this does **not** change: the first run of a patient whose initial vector is new still pays one
regeneration per changed target, so a workload that never repeats a patient is still bound by it; and
each extra pinned instance is a whole compiled model in RSS, on top of the §5 figures. The guidance in
the last section therefore stands with one amendment — `apply: "initial"` is a cost declaration about
*changing* a covariate, not about using one.

Re-running `python benchmarks/format_compare.py --phases sbml,bind` on the current code would put
these numbers in the tables properly; it was not done here.
