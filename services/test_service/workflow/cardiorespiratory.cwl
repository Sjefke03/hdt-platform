class: Workflow
cwlVersion: "HDT-CWL-1.1"
label: "Cardiorespiratory Health Assessment (Conditional)"
doc: >
  Four-step pipeline demonstrating HDT-CWL-1.1 features: step output chaining,
  conditional branching on patient_weight, and coalesce merging.
  Step 1 (input_validator) validates inputs and passes them downstream.
  Steps 2a/2b are mutually exclusive respiratory models gated by patient weight:
  light_respiratory runs for weight < 75 kg, heavy_respiratory for >= 75 kg.
  Step 3 (blood_model) uses coalesce to consume SpO2 from whichever branch ran.
  All step in/out handles are ontology term codes (the platform I/O contract):
  the container reads and writes exactly these codes.

inputs:
  patient_weight:
    type: float
    ontologyTermCode: "29463-7"
    doc: "Patient body weight in kg"
  breathing_rate:
    type: float
    ontologyTermCode: "9279-1"
    doc: "Respiratory rate in breaths per minute"
  heart_rate:
    type: float
    ontologyTermCode: "8867-4"
    doc: "Heart rate in beats per minute"

outputs:
  validated_weight:
    type: float
    outputSource: input_validator/29463-7
    ontologyTermCode: "29463-7"
    doc: "Validated body weight (kg) — carries a body-weight nudge"
    notification:
      condition_type: "THRESHOLD_GT"
      threshold: 75
      display_name: "Body weight"
      message: "Your recorded body weight is above 75 kg — a good moment to review a Mediterranean-style eating pattern and daily activity with your coach."
      enabled_by_default: true
  fvc:
    type: float
    outputSource:
      coalesce: [light_respiratory/19218-7, heavy_respiratory/19218-7]
    ontologyTermCode: "19218-7"
    doc: "Forced vital capacity (L)"
  fev1:
    type: float
    outputSource:
      coalesce: [light_respiratory/20150-9, heavy_respiratory/20150-9]
    ontologyTermCode: "20150-9"
    doc: "Forced expiratory volume in 1 second (L)"
  o2_saturation:
    type: float
    outputSource:
      coalesce: [light_respiratory/59408-5, heavy_respiratory/59408-5]
    ontologyTermCode: "59408-5"
    doc: "Oxygen saturation (%)"
  fev1_fvc_ratio:
    type: float
    outputSource:
      coalesce: [light_respiratory/HDT-LUNG-FEV1-FVC-RATIO, heavy_respiratory/HDT-LUNG-FEV1-FVC-RATIO]
    ontologyTermCode: "HDT-LUNG-FEV1-FVC-RATIO"
    doc: "FEV1/FVC ratio"
  diagnosis:
    type: string
    outputSource: blood_model/HDT-BLOOD-DIAGNOSIS
    ontologyTermCode: "HDT-BLOOD-DIAGNOSIS"
    doc: "Risk classification: normal | elevated | high"
  risk_score:
    type: float
    outputSource: blood_model/HDT-BLOOD-RISK-SCORE
    ontologyTermCode: "HDT-BLOOD-RISK-SCORE"
    doc: "Composite cardiorespiratory risk score 0-100"
  hemoglobin:
    type: float
    outputSource: blood_model/HDT-BLOOD-HEMOGLOBIN
    ontologyTermCode: "HDT-BLOOD-HEMOGLOBIN"
    doc: "Estimated hemoglobin (g/dL)"

steps:
  input_validator:
    run: "input-validator:1.0.0"
    in:
      "29463-7": patient_weight
      "9279-1": breathing_rate
      "8867-4": heart_rate
    out: ["29463-7", "9279-1", "8867-4"]

  light_respiratory:
    run: "lung-function-model:1.0.0"
    when: "inputs.patient_weight < 75"
    in:
      "29463-7": input_validator/29463-7
      "9279-1": input_validator/9279-1
    out: ["19218-7", "20150-9", "59408-5", "HDT-LUNG-FEV1-FVC-RATIO"]

  heavy_respiratory:
    run: "heavy-respiratory-model:1.0.0"
    when: "inputs.patient_weight >= 75"
    in:
      "29463-7": input_validator/29463-7
      "9279-1": input_validator/9279-1
    out: ["19218-7", "20150-9", "59408-5", "HDT-LUNG-FEV1-FVC-RATIO"]

  blood_model:
    run: "blood-analysis-model:1.0.0"
    in:
      "59408-5":
        coalesce: [light_respiratory/59408-5, heavy_respiratory/59408-5]
      "29463-7": input_validator/29463-7
      "8867-4": input_validator/8867-4
    out: ["HDT-BLOOD-DIAGNOSIS", "HDT-BLOOD-HEMOGLOBIN", "HDT-BLOOD-RISK-SCORE"]
