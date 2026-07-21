-- Seed: HDT-CARDIO test models and cardiorespiratory service (CWL-1.1).
--
-- Prerequisites:
--   1. The Flyway baseline migration applied (structural schema + reference data:
--      singleton ontology + data_types).
--   2. This file is idempotent — safe to re-run.
--
-- What this creates:
--   * HDT-CARDIO system + terms (LOINC and custom) for all four models
--   * lung-function-model, blood-analysis-model, input-validator,
--     heavy-respiratory-model — executable + version + I/O contracts
--   * cardiorespiratory-assessment service + service_version v2.0.0
--     with CWL-1.1 conditional workflow_definition
--   * service_executable pipeline entries for all four steps

-- ── HDT-CARDIO system ──────────────────────────────────────────────────────────
INSERT INTO system (ontology_id, name, version, format)
SELECT o.id, 'HDT-CARDIO', 'HDT-CARDIO-1.0.0', 'JSON-LD'
FROM ontology o
WHERE o.name = 'Canonical Ontology'
ON CONFLICT (name, version) DO NOTHING;

-- ── Terms ──────────────────────────────────────────────────────────────────────
WITH terms (dtype, code, display_name, attrs) AS (
    VALUES
    -- LOINC physiological inputs
    ('SCALAR', '29463-7',  'Body Weight',      '{"unit":"kg",          "loinc":"29463-7"}'),
    ('SCALAR', '9279-1',   'Respiratory Rate',  '{"unit":"/min",        "loinc":"9279-1"}'),
    ('SCALAR', '8867-4',   'Heart Rate',        '{"unit":"/min",        "loinc":"8867-4"}'),
    -- LOINC lung function outputs
    ('SCALAR', '19218-7',  'FVC',               '{"unit":"L",           "loinc":"19218-7"}'),
    ('SCALAR', '20150-9',  'FEV1',              '{"unit":"L",           "loinc":"20150-9"}'),
    ('SCALAR', '59408-5',  'SpO2',              '{"unit":"%",           "loinc":"59408-5"}'),
    -- HDT-CARDIO custom outputs
    ('SCALAR',      'HDT-LUNG-FEV1-FVC-RATIO', 'FEV1/FVC Ratio',                '{"unit":"ratio"}'),
    ('SCALAR',      'HDT-BLOOD-HEMOGLOBIN',    'Estimated Hemoglobin',           '{"unit":"g/dL"}'),
    ('SCALAR',      'HDT-BLOOD-RISK-SCORE',    'Cardiorespiratory Risk Score',   '{"unit":"score","range":"0-100"}'),
    ('CATEGORICAL', 'HDT-BLOOD-DIAGNOSIS',     'Cardiorespiratory Diagnosis',    '{"values":["normal","elevated","high"]}')
)
INSERT INTO term (system_id, code, display_name, attributes)
SELECT s.id, t.code, t.display_name, t.attrs::jsonb
FROM terms t
JOIN system    s  ON s.name = 'HDT-CARDIO' AND s.version = 'HDT-CARDIO-1.0.0'
ON CONFLICT (system_id, code) DO NOTHING;

-- data_type lives on value_term (v2 §1 / C2): these HDT-CARDIO terms are all leaf
-- measurable values, so each gets a value_term row carrying its data_type. Without this
-- they would classify as conceptual and never be handed to models / stored as observations.
INSERT INTO value_term (term_id, data_type_id)
SELECT term_row.id, dt.id
FROM (VALUES
    ('SCALAR', '29463-7'), ('SCALAR', '9279-1'), ('SCALAR', '8867-4'),
    ('SCALAR', '19218-7'), ('SCALAR', '20150-9'), ('SCALAR', '59408-5'),
    ('SCALAR', 'HDT-LUNG-FEV1-FVC-RATIO'), ('SCALAR', 'HDT-BLOOD-HEMOGLOBIN'),
    ('SCALAR', 'HDT-BLOOD-RISK-SCORE'), ('CATEGORICAL', 'HDT-BLOOD-DIAGNOSIS')
) AS v(dtype, code)
JOIN system    s        ON s.name = 'HDT-CARDIO' AND s.version = 'HDT-CARDIO-1.0.0'
JOIN term      term_row ON term_row.code = v.code AND term_row.system_id = s.id
JOIN data_type dt       ON dt.name = v.dtype
ON CONFLICT (term_id) DO NOTHING;

-- ── DT Models ──────────────────────────────────────────────────────────────────
INSERT INTO executable (name, description)
VALUES
    ('lung-function-model',
     'Estimates FVC, FEV1, SpO2, and FEV1/FVC ratio from patient weight '
     'and respiratory rate using a simplified Quanjer reference formula.'),
    ('blood-analysis-model',
     'Estimates hemoglobin, cardiorespiratory risk score, and diagnosis '
     'from SpO2 (piped from a respiratory model), heart rate, and body weight.'),
    ('input-validator',
     'Validates and clamps physiological inputs before pipeline execution.'),
    ('heavy-respiratory-model',
     'Estimates FVC, FEV1, SpO2, and FEV1/FVC ratio for patients >= 75 kg '
     'using an adjusted Quanjer formula calibrated for heavier patients.')
ON CONFLICT (name) DO NOTHING;

-- ── DT Model Versions ──────────────────────────────────────────────────────────
INSERT INTO executable_version (executable_id, image_uri, is_active, execution_command)
SELECT m.id, 'executable_registry:5000/lung-function-model:1.0.0', true, '[]'::jsonb
FROM executable m
WHERE m.name = 'lung-function-model'
  AND NOT EXISTS (SELECT 1 FROM executable_version v WHERE v.executable_id = m.id);

INSERT INTO executable_version (executable_id, image_uri, is_active, execution_command)
SELECT m.id, 'executable_registry:5000/blood-analysis-model:1.0.0', true, '[]'::jsonb
FROM executable m
WHERE m.name = 'blood-analysis-model'
  AND NOT EXISTS (SELECT 1 FROM executable_version v WHERE v.executable_id = m.id);

INSERT INTO executable_version (executable_id, image_uri, is_active, execution_command)
SELECT m.id, 'executable_registry:5000/input-validator:1.0.0', true, '[]'::jsonb
FROM executable m
WHERE m.name = 'input-validator'
  AND NOT EXISTS (SELECT 1 FROM executable_version v WHERE v.executable_id = m.id);

INSERT INTO executable_version (executable_id, image_uri, is_active, execution_command)
SELECT m.id, 'executable_registry:5000/heavy-respiratory-model:1.0.0', true, '[]'::jsonb
FROM executable m
WHERE m.name = 'heavy-respiratory-model'
  AND NOT EXISTS (SELECT 1 FROM executable_version v WHERE v.executable_id = m.id);

-- ── I/O Contracts (executable_term) ──────────────────────────────────────────────
WITH io (executable_name, term_code, io_type, is_required) AS (
    VALUES
    -- lung-function-model
    ('lung-function-model', '29463-7',                'INPUT',  true),
    ('lung-function-model', '9279-1',                 'INPUT',  true),
    ('lung-function-model', '19218-7',                'OUTPUT', true),
    ('lung-function-model', '20150-9',                'OUTPUT', true),
    ('lung-function-model', '59408-5',                'OUTPUT', true),
    ('lung-function-model', 'HDT-LUNG-FEV1-FVC-RATIO','OUTPUT', true),
    -- blood-analysis-model
    ('blood-analysis-model', '59408-5',               'INPUT',  true),
    ('blood-analysis-model', '8867-4',                'INPUT',  true),
    ('blood-analysis-model', '29463-7',               'INPUT',  true),
    ('blood-analysis-model', 'HDT-BLOOD-HEMOGLOBIN',  'OUTPUT', true),
    ('blood-analysis-model', 'HDT-BLOOD-RISK-SCORE',  'OUTPUT', true),
    ('blood-analysis-model', 'HDT-BLOOD-DIAGNOSIS',   'OUTPUT', true),
    -- input-validator: same LOINC codes appear as both INPUT and OUTPUT
    ('input-validator', '29463-7', 'INPUT',  true),
    ('input-validator', '9279-1',  'INPUT',  true),
    ('input-validator', '8867-4',  'INPUT',  true),
    ('input-validator', '29463-7', 'OUTPUT', true),
    ('input-validator', '9279-1',  'OUTPUT', true),
    ('input-validator', '8867-4',  'OUTPUT', true),
    -- heavy-respiratory-model: same I/O interface as lung-function-model
    ('heavy-respiratory-model', '29463-7',                'INPUT',  true),
    ('heavy-respiratory-model', '9279-1',                 'INPUT',  true),
    ('heavy-respiratory-model', '19218-7',                'OUTPUT', true),
    ('heavy-respiratory-model', '20150-9',                'OUTPUT', true),
    ('heavy-respiratory-model', '59408-5',                'OUTPUT', true),
    ('heavy-respiratory-model', 'HDT-LUNG-FEV1-FVC-RATIO','OUTPUT', true)
)
INSERT INTO executable_term (executable_version_id, term_id, io_type, is_required)
SELECT mv.id, t.id, io.io_type, io.is_required
FROM io
JOIN executable          m  ON m.name         = io.executable_name
JOIN executable_version  mv ON mv.executable_id = m.id AND mv.is_active = true
JOIN system            s  ON s.name = 'HDT-CARDIO' AND s.version = 'HDT-CARDIO-1.0.0'
JOIN term              t  ON t.code = io.term_code AND t.system_id = s.id
ON CONFLICT (executable_version_id, term_id, io_type) DO NOTHING;

-- ── Service ────────────────────────────────────────────────────────────────────
INSERT INTO service (name, description)
VALUES (
    'cardiorespiratory-assessment',
    'Four-step conditional cardiorespiratory assessment. Validates inputs, '
    'selects a respiratory model by patient weight (< 75 kg -> light branch, '
    '>= 75 kg -> heavy branch), then runs blood analysis using the merged SpO2 output.'
)
ON CONFLICT (name) DO NOTHING;

-- Deactivate legacy v1.0.0 service version if it exists
UPDATE service_version
SET is_active = FALSE
WHERE service_id = (SELECT id FROM service WHERE name = 'cardiorespiratory-assessment')
  AND version_tag = '1.0.0';

-- ── Service Version v2.0.0 (CWL-1.1 conditional workflow) ────────────────────
INSERT INTO service_version (service_id, version_tag, is_active, workflow_definition)
SELECT s.id, '2.0.0', true, '{
  "class": "Workflow",
  "cwlVersion": "HDT-CWL-1.1",
  "label": "Cardiorespiratory Health Assessment (Conditional)",
  "inputs": {
    "patient_weight": {"type": "float", "ontologyTermCode": "29463-7"},
    "breathing_rate":  {"type": "float", "ontologyTermCode": "9279-1"},
    "heart_rate":      {"type": "float", "ontologyTermCode": "8867-4"}
  },
  "outputs": {
    "validated_weight": {
      "type": "float",
      "outputSource": "input_validator/29463-7",
      "ontologyTermCode": "29463-7",
      "notification": {"condition_type": "THRESHOLD_GT", "threshold": 75, "display_name": "Body weight", "message": "Your recorded body weight is above 75 kg — a good moment to review a Mediterranean-style eating pattern and daily activity with your coach.", "enabled_by_default": true}
    },
    "fvc":        {"type": "float",  "outputSource": {"coalesce": ["light_respiratory/19218-7",  "heavy_respiratory/19218-7"]},  "ontologyTermCode": "19218-7"},
    "fev1":       {"type": "float",  "outputSource": {"coalesce": ["light_respiratory/20150-9", "heavy_respiratory/20150-9"]}, "ontologyTermCode": "20150-9"},
    "diagnosis":  {"type": "string", "outputSource": "blood_model/HDT-BLOOD-DIAGNOSIS",  "ontologyTermCode": "HDT-BLOOD-DIAGNOSIS"},
    "risk_score": {"type": "float",  "outputSource": "blood_model/HDT-BLOOD-RISK-SCORE", "ontologyTermCode": "HDT-BLOOD-RISK-SCORE"}
  },
  "steps": {
    "input_validator": {
      "run": "input-validator:1.0.0",
      "in": {"29463-7": "patient_weight", "9279-1": "breathing_rate", "8867-4": "heart_rate"},
      "out": ["29463-7", "9279-1", "8867-4"]
    },
    "light_respiratory": {
      "run": "lung-function-model:1.0.0",
      "when": "inputs.patient_weight < 75",
      "in": {"29463-7": "input_validator/29463-7", "9279-1": "input_validator/9279-1"},
      "out": ["19218-7", "20150-9", "59408-5", "HDT-LUNG-FEV1-FVC-RATIO"]
    },
    "heavy_respiratory": {
      "run": "heavy-respiratory-model:1.0.0",
      "when": "inputs.patient_weight >= 75",
      "in": {"29463-7": "input_validator/29463-7", "9279-1": "input_validator/9279-1"},
      "out": ["19218-7", "20150-9", "59408-5", "HDT-LUNG-FEV1-FVC-RATIO"]
    },
    "blood_model": {
      "run": "blood-analysis-model:1.0.0",
      "in": {
        "59408-5":  {"coalesce": ["light_respiratory/59408-5", "heavy_respiratory/59408-5"]},
        "29463-7": "input_validator/29463-7",
        "8867-4":  "input_validator/8867-4"
      },
      "out": ["HDT-BLOOD-DIAGNOSIS", "HDT-BLOOD-HEMOGLOBIN", "HDT-BLOOD-RISK-SCORE"]
    }
  }
}'::jsonb
FROM service s
WHERE s.name = 'cardiorespiratory-assessment'
ON CONFLICT (service_id, version_tag) DO NOTHING;

-- ── Service Pipeline entries for v2.0.0 ───────────────────────────────────────
-- step_order is informational; CWL is the authoritative execution order
INSERT INTO service_executable (service_version_id, executable_version_id, step_order)
SELECT sv.id, mv.id, steps.step_order
FROM (VALUES
    ('input-validator',         1),
    ('lung-function-model',     2),
    ('heavy-respiratory-model', 3),
    ('blood-analysis-model',    4)
) AS steps(executable_name, step_order)
JOIN executable          m  ON m.name         = steps.executable_name
JOIN executable_version  mv ON mv.executable_id = m.id AND mv.is_active = true
JOIN service           s  ON s.name = 'cardiorespiratory-assessment'
JOIN service_version   sv ON sv.service_id = s.id AND sv.version_tag = '2.0.0'
ON CONFLICT (service_version_id, step_order) DO NOTHING;
