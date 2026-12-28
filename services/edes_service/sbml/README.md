# EDES as SBML

`edes.xml` is the EDES glucose-insulin model (`edesode!` in [`../src/model.jl`](../src/model.jl)) as an
SBML document. Three manifests run it as the cgm, ogtt3 and ogtt4 predictors in the platform's
[`sbml` format](../../../documentation/v4/executable-formats.md): inside `executable_runners`, without
a container.

| Executable | Same answers as | Service |
|---|---|---|
| `edes-cgm-predictor-sbml` | `edes-cgm-predictor` | `edes-cgm-prediction-sbml` |
| `edes-ogtt3-predictor-sbml` | `edes-ogtt3-predictor` | `edes-ogtt3-prediction-sbml` |
| `edes-ogtt4-predictor-sbml` | `edes-ogtt4-predictor` | `edes-ogtt4-prediction-sbml` |

Inputs, outputs, bounds and defaults are those of the Docker predictors. One thing differs: the
series are sampled every minute, not at the time points the Julia solver happened to choose.

`start_demo.sh` registers all three next to the Docker ones. Nobody is enrolled in them, so to use one:

```bash
curl -X POST localhost:18000/user/enroll -H 'Content-Type: application/json' \
  -d '{"user_id": "user-001", "service_id": "edes-ogtt3-prediction-sbml"}'
```

A user enrolled in both versions gets two predictions per meal, written to the same terms.

## What stays in Docker

- **Estimators.** They fit parameters with 300 Nelder-Mead runs; the `sbml` format only simulates.
- **Cumulative predictors.** They take a list of meals of any length and a horizon per request; the
  format has neither list inputs nor a horizon that varies per run.

## How it is checked

`reference/*.json` holds 23 cases computed by `tools/generate_reference.jl`, which includes
`src/model.jl` and integrates the Julia function itself. Both runners are tested against them, within
1e-5 relative:

```bash
cd code/rust && cargo test -p hdt-sbml edes
PYTHONPATH=code python -m pytest code/tests/test_sbml_reference_fixtures.py
```

Against the container's own recorded output (`../testoutput`), plasma glucose differs by at most
0.0006 mmol/L, which is the container solver's tolerance.

## Changing the model

`tools/build.py` writes `edes.xml` and the manifests. After changing an equation or constant in
`src/`, change it there too, then run both scripts:

```bash
pip install python-libsbml && python tools/build.py
julia tools/generate_reference.jl
```

## Two properties of EDES itself

Both hold for the Docker predictors too, and the SBML version keeps them.

- **Body weight has no effect.** `Vg` is 17 L divided by body weight, and the equations only ever use
  `Vg` multiplied by body weight.
- **Every patient starts from the same basal values.** The predictors use the scenario's built-in
  example (6.1 mmol/L for cgm, 5.4 for ogtt3 and ogtt4, insulin 7.9 mU/L), not the patient's.

## Licence

The manifests say `NOASSERTION`, because neither this repository nor EDES_container states a licence.
Set `provenance.license` in `tools/build.py` once there is one. The model is from Maas et al. 2015,
[doi:10.1177/1932296814562607](https://doi.org/10.1177/1932296814562607), with the equations as in
[`EDES_Explained.pdf`](../EDES_Explained.pdf).
