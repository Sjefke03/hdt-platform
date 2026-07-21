# test_models

Reference implementation of a two-step CWL workflow for the HDT platform.

## Contents

```
test_models/
├── ontology/
│   └── ontology.json          ← HDT-CARDIO-1.0.0 ontology (upload first)
├── lung_model/
│   ├── model.py               ← Python model (reads /data/input.json, writes /data/output.json)
│   ├── Dockerfile
│   ├── requirements.txt
│   └── manifest.json          ← model upload payload
├── blood_model/
│   ├── model.py
│   ├── Dockerfile
│   ├── requirements.txt
│   └── manifest.json
└── workflow/
    ├── cardiorespiratory.cwl  ← CWL workflow definition (YAML, human-readable)
    ├── service_manifest.json  ← service upload payload (CWL embedded as JSON)
    ├── seed_service.sql       ← alternative: directly seed the DB
    └── example_inputs.json    ← sample inputs for end-to-end test
```

## Workflow overview

The cardiorespiratory pipeline is a two-step sequential workflow:

1. **lung_model** — takes `patient_weight` and `breathing_rate`, outputs `fvc`, `fev1`, `o2_saturation`, `fev1_fvc_ratio`
2. **blood_model** — takes `o2_saturation` **from lung_model output**, plus `patient_weight` and `heart_rate` from the original inputs

The `o2_saturation` output of step 1 is wired directly into step 2 without any intermediate storage. This is the key CWL variable-passing feature the orchestrator implements.

---

## Setup steps

### 1. Start the platform

```bash
cd human-digital-twin/Code
docker-compose --profile database up -d
docker-compose --profile migrate up
docker-compose --profile seed up
docker-compose --profile default up
```

### 2. Build and push model images

```bash
# From Thesis/ root
docker build -t executable_registry:5000/lung-function-model:1.0.0 test_models/lung_model/
docker push executable_registry:5000/lung-function-model:1.0.0

docker build -t executable_registry:5000/blood-analysis-model:1.0.0 test_models/blood_model/
docker push executable_registry:5000/blood-analysis-model:1.0.0
```

### 3. Upload ontology

```bash
curl -s -X POST http://localhost:18001/ontology/upload \
  -H "Content-Type: application/json" \
  -d @test_models/ontology/ontology.json
```

### 4. Upload models

```bash
curl -s -X POST http://localhost:18001/executable/upload \
  -H "Content-Type: application/json" \
  -d @test_models/lung_model/manifest.json

curl -s -X POST http://localhost:18001/executable/upload \
  -H "Content-Type: application/json" \
  -d @test_models/blood_model/manifest.json
```

### 5. Seed the service (option A — SQL direct)

```bash
docker exec -i $(docker ps -qf "name=postgres") \
  psql -U platform -d hdt_db < test_models/workflow/seed_service.sql
```

### 6. Enroll a user

```bash
curl -s -X POST http://localhost:18000/user/enroll \
  -H "Content-Type: application/json" \
  -d '{"user_id": "test-user-1", "service_name": "cardiorespiratory-assessment"}'
```

### 7. Trigger a run

```bash
curl -s -X POST http://localhost:18000/executable/run \
  -H "Content-Type: application/json" \
  -d '{
    "user_id": "test-user-1",
    "service_name": "cardiorespiratory-assessment",
    "inputs": {"patient_weight": 75.0, "breathing_rate": 16.0, "heart_rate": 72.0}
  }'
```

### 8. Verify results

```bash
curl -s http://localhost:18000/user/runs?user_id=test-user-1
```

Expected: two `executable_request` records (step_order 1 and 2), with `blood_model` receiving `o2_saturation` from `lung_model` output.

---

## Testing models locally

You can run either model directly using Docker without the full platform:

Inputs and outputs are keyed by **ontology term code** (the platform I/O contract):

```bash
# lung_model  (29463-7 weight, 9279-1 breathing rate)
echo '{"29463-7": 75.0, "9279-1": 16.0}' > /tmp/input.json
docker run --rm \
  -v /tmp/input.json:/data/input.json \
  -v /tmp:/data \
  executable_registry:5000/lung-function-model:1.0.0
cat /tmp/output.json
# Expected: {"19218-7": 2.925, "20150-9": 2.34, "59408-5": 98.0, "HDT-LUNG-FEV1-FVC-RATIO": 0.8}

# blood_model (59408-5 SpO2 from a respiratory model, 8867-4 heart rate, 29463-7 weight)
echo '{"59408-5": 98.0, "8867-4": 72.0, "29463-7": 75.0}' > /tmp/input.json
docker run --rm \
  -v /tmp/input.json:/data/input.json \
  -v /tmp:/data \
  executable_registry:5000/blood-analysis-model:1.0.0
cat /tmp/output.json
# Expected: {"HDT-BLOOD-HEMOGLOBIN": 15.0, "HDT-BLOOD-RISK-SCORE": <~10>, "HDT-BLOOD-DIAGNOSIS": "normal"}
```

---

## Model contracts

### lung-function-model

The I/O key **is** the ontology term code.

| Direction | I/O key (= term code) | Name | Unit |
|-----------|-----------------------|------|------|
| INPUT | `29463-7` (LOINC) | Body weight | kg |
| INPUT | `9279-1` (LOINC) | Respiratory rate | breaths/min |
| OUTPUT | `19218-7` (LOINC) | FVC | L |
| OUTPUT | `20150-9` (LOINC) | FEV1 | L |
| OUTPUT | `59408-5` (LOINC) | SpO2 | % |
| OUTPUT | `HDT-LUNG-FEV1-FVC-RATIO` | FEV1/FVC ratio | ratio |

### blood-analysis-model

The I/O key **is** the ontology term code.

| Direction | I/O key (= term code) | Name | Unit |
|-----------|-----------------------|------|------|
| INPUT | `59408-5` (LOINC) | SpO2 | % |
| INPUT | `8867-4` (LOINC) | Heart rate | bpm |
| INPUT | `29463-7` (LOINC) | Body weight | kg |
| OUTPUT | `HDT-BLOOD-HEMOGLOBIN` | Estimated hemoglobin | g/dL |
| OUTPUT | `HDT-BLOOD-RISK-SCORE` | Risk score | score |
| OUTPUT | `HDT-BLOOD-DIAGNOSIS` | Diagnosis | — |
