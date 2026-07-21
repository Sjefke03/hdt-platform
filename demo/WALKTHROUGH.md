# Demo walkthrough — a brand-new "caffeine" measurement, end to end

This is a full, hands-on tour of the platform's low-code / model-agnostic path. It registers a
**brand-new measurement type** (plasma caffeine concentration — deliberately *not* glucose), makes it
run, visualizes it as a line graph, and fires a nudge on it — **without touching any platform code**.

Everything here lives in this one `demo/` folder. The model is a trivial
single-compartment pharmacokinetic decay:

```
C(t) = (dose / Vd) · exp(-ke · t)     [mg/L]
```

You log a caffeine dose (mg); the model emits the decay curve (line graph) and the residual level after
8 h (the scalar the nudge thresholds on). An espresso (~80 mg) decays to ~0.74 mg/L, below the 1.0 mg/L
threshold, so the "Low caffeine — time for another coffee" nudge fires. A large dose stays above the
threshold and no nudge fires, so the trigger is genuinely conditional.

## What you'll touch

| Artifact | File |
|---|---|
| Ontology (3 terms) | `demo/demo_ontology.json` |
| Executable (container + manifest) | `demo/demo-caffeine/{Dockerfile,model.py,manifest.json}` |
| Service (workflow + trigger + nudge) | `demo/service_manifest_demo.json` |
| Dashboard / visualization manifest | `demo/dashboard_demo.json` |

The three ontology terms:

| Term code | role | data_type | unit |
|---|---|---|---|
| `HDT-DEMO-CAFFEINE-DOSE` | input you log; the auto-run trigger | SCALAR | mg |
| `HDT-DEMO-CAFFEINE-CONC` | the exponential decay curve → line graph | TIME_SERIES | mg/L |
| `HDT-DEMO-CAFFEINE-LEVEL` | residual level at 8 h → nudge threshold | SCALAR | mg/L |

## Prerequisites

The platform must be running (`./start_demo.sh` at least once). Endpoints:

- Management UI: http://localhost:5174 · User UI: http://localhost:5173
- Management API: http://localhost:18001 · User API: http://localhost:18000
- Local executable registry: `localhost:8005`

---

## Step 0 — Build + push the executable image

The one non-UI step (registry push is "automated infrastructure"). From the repo root:

```bash
docker build -t localhost:8005/demo-caffeine:1.0.0 demo/demo-caffeine
docker push  localhost:8005/demo-caffeine:1.0.0
```

The manifest references the image as `executable_registry:5000/demo-caffeine:1.0.0` (the in-cluster
registry hostname); the model runner remaps `executable_registry:5000` → the registry it pulls from.

---

## Step 1 — Upload the ontology (the new vocabulary)

**UI:** Management → **Ontology** → Upload → pick `demo/demo_ontology.json` → confirm the
preview. After reload, the graph shows a new colored **HDT-DEMO** system with the three terms and the two
`AFFECTS` edges. Click `HDT-DEMO-CAFFEINE-CONC` to see its code / unit / class.

**curl:**
```bash
curl -s -X POST http://localhost:18001/ontology/upload \
  -H 'Content-Type: application/json' \
  -d "{\"ontology\": $(cat demo/demo_ontology.json)}"
```

Foundation/domain order does not matter here — HDT-DEMO is self-contained (no cross-system references).

---

## Step 2 — Upload the executable manifest (the runnable model)

**UI:** Management → **Executable Management** → Upload → `demo/demo-caffeine/manifest.json`
→ confirm the preview (`demo-caffeine`, the image URI, ontology tag `HDT-DEMO-1.0.0`, 1 input + 2 outputs).
The card should show `stored`, and after Step 0 also `in registry`.

**curl:**
```bash
curl -s -X POST http://localhost:18001/executable/upload \
  -H 'Content-Type: application/json' \
  -d "{\"manifest\": $(cat demo/demo-caffeine/manifest.json)}"
```

Upload validates that every term code the manifest uses is already registered (Step 1 must come first).

---

## Step 3 — Upload the service (workflow + trigger + nudge)

**UI:** Management → **Services** → Upload → `demo/service_manifest_demo.json`.
Then open it in the **Service Editor** to inspect the wiring:
- the input node `dose` has its **trigger** on → this is the SINGLE_TERM auto-run trigger (logging a
  caffeine dose fires the service).
- click the **output node `caffeine_level`** → the **Notification (nudge)** panel shows the pre-authored
  rule: condition **When value < threshold**, threshold **1.0**, message "Your caffeine has worn off…".
  This is the "make a nudge and set the trigger on that data type" step — you can edit the threshold /
  message here and re-upload, or leave it as shipped.

**curl:**
```bash
curl -s -X POST http://localhost:18001/service/upload \
  -H 'Content-Type: application/json' \
  -d "{\"service_manifest\": $(cat demo/service_manifest_demo.json)}"
```

On upload the platform materializes the trigger (`service_trigger`) and the nudge (`notifiable`) rows.

---

## Step 4 — Enroll the user

**UI:** User app → **Services** → Enroll on **Caffeine Tracker (demo)**.

**curl:**
```bash
curl -s -X POST http://localhost:18000/user/enroll \
  -H 'Content-Type: application/json' \
  -d '{"user_id":"user-001","service_id":"demo-caffeine-service"}'
```

Enrollment is what turns the service's SINGLE_TERM trigger into a live listener for this user.

---

## Step 5 — Log a caffeine dose → the run auto-fires

**UI:** User app → **Data** → open `HDT-DEMO-CAFFEINE-DOSE`, enter **80**, submit. You should see
"Model run triggered" and a new row in run history.

**curl:**
```bash
curl -s -X POST http://localhost:18000/user/data \
  -H 'Content-Type: application/json' \
  -d '{"user_id":"user-001","loinc_code":"HDT-DEMO-CAFFEINE-DOSE","unit":"mg","entries":[{"value":80}]}'
```

Confirm the run:
```bash
curl -s "http://localhost:18000/user/runs?user_id=user-001"   # a completed demo-caffeine-service run
```
The run's outputs carry `HDT-DEMO-CAFFEINE-CONC` as `{timestamps_min, values}` and
`HDT-DEMO-CAFFEINE-LEVEL` as the residual scalar.

---

## Step 6 — Get the line graph on a dashboard

Two ways — both land the same result (the user app auto-renders `{timestamps_min, values}` for the
bound term). The dashboard is a "visualization manifest" like the other three uploads.

**6a — Upload the manifest (symmetric with steps 1–3):** Management → **Dashboards** →
**Upload Dashboard** → pick `demo/dashboard_demo.json` → confirm the preview (service, widget count,
component types) → upload. Re-uploading the same name for the same service is a no-op (`already_exists`).

**6b — Or build it live (the "easily add it" step):** Management → **Dashboards** → select **Caffeine
Tracker (demo)** → **Create** a dashboard → drag a **Time Series** widget onto the canvas → click it →
in **Data Bindings** pick `HDT-DEMO-CAFFEINE-CONC` → set color (e.g. `#a16207`) and unit `mg/L` → save.

Either way, open the service dashboard in the user app: the decaying caffeine line renders.

(There is also the standalone CLI `python upload_dashboards.py <api_base> demo/dashboard_demo.json` for
scripted seeding; the **Upload Dashboard** button is the in-UI equivalent, hitting `POST /dashboard/upload`.)

---

## Step 7 — See the nudge

**UI:** User app → **Nudges / Notifications** → the "Low caffeine" nudge appears (fired because the 80 mg
dose decays to ~0.74 mg/L < 1.0).

**curl:**
```bash
curl -s "http://localhost:18000/user/nudges?user_id=user-001&limit=50"
```

Try it again with a large dose (e.g. `entries:[{"value":300}]`) — the residual stays above 1.0 mg/L, so
**no** nudge fires. That is the threshold doing real work, not always-on.

---

## If something is silent (debugging)

The container I/O contract: it reads `/data/input.json` keyed by ontology term code and writes
`/data/output.json` keyed by the native output names (`caffeine_conc`, `caffeine_level`) that the service
manifest maps to the term codes via `outputSource` + `ontologyTermCode`. If a run completes but no
observation or nudge appears, that mapping is the usual culprit — check that the manifest OUTPUT `name`s,
the workflow step `out` names, and the container output keys all match (they do, as shipped).

Watch the logs while you submit a dose:
```bash
docker compose -f code/docker-compose.yml logs -f user_data_manager nudger
```
Look for `auto-trigger check … subscriptions=1` (Step 5 fired the service) and the nudger's
generate-nudges line (Step 7).

## Smoke-test the model without the stack

```bash
mkdir -p /tmp/caf && cp demo/demo-caffeine/example_input.json /tmp/caf/input.json
docker run --rm -v /tmp/caf:/data localhost:8005/demo-caffeine:1.0.0
cat /tmp/caf/output.json   # 33-point decaying curve + caffeine_level ~0.74
```
