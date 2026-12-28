# EDES as SBML

`edes.xml` is the EDES glucose-insulin model (`edesode!` in [`../src/model.jl`](../src/model.jl)) as an
SBML document. `edes_day.xml` is the same model with a slot for each meal of a day
(`make_cumulative_rhs` there). The manifests run them in the platform's
[`sbml` format](../../../documentation/v4/executable-formats.md): inside `executable_runners`, without
a container.

| Executable | Same answers as | Service |
|---|---|---|
| `edes-cgm-estimator-sbml` | `edes-cgm-estimator` | `edes-cgm`, step `calibrate` |
| `edes-ogtt3-estimator-sbml` | `edes-ogtt3-estimator` | `edes-ogtt3`, step `calibrate` |
| `edes-ogtt4-estimator-sbml` | `edes-ogtt4-estimator` | `edes-ogtt4`, step `calibrate` |
| `edes-cgm-cumulative-sbml` | `edes-cgm-cumulative` | `edes-cgm`, step `accumulate` |
| `edes-ogtt3-cumulative-sbml` | `edes-ogtt3-cumulative` | `edes-ogtt3`, step `accumulate` |
| `edes-ogtt4-cumulative-sbml` | `edes-ogtt4-cumulative` | `edes-ogtt4`, step `accumulate` |
| `edes-cgm-predictor-sbml` | `edes-cgm-predictor` | `edes-cgm-prediction` |
| `edes-ogtt3-predictor-sbml` | `edes-ogtt3-predictor` | `edes-ogtt3-prediction` |
| `edes-ogtt4-predictor-sbml` | `edes-ogtt4-predictor` | `edes-ogtt4-prediction` |

Inputs, outputs, bounds, defaults, limits and texts are those of the Docker executables. What differs:

- The predictors and estimators sample their series every minute, not at the time points the Julia
  solver happened to choose. The findings are read from that finer curve: the peak is the real peak,
  and the insulinogenic index is taken at 30 minutes, not at the first solver point after it. A
  person very close to a limit can therefore get another finding than from the container.
- A fit starts from fixed points, so the same measurements always give the same parameters. The
  container starts from random ones.
- One episode, which ends when four hours pass without eating, has room for 100 intakes (`MEAL_SLOTS`
  in `tools/build.py`); more is an error.
- Measurements after 240 minutes are an error. The container could not fit them either, but
  answered with meaningless parameters.
- A day needs its meal sequence; the container also took a single `HDT-EDES-MEAL-DOSE` instead,
  which no service sends.

The prediction services run these since their version 1.1.0, so every logged meal and every what-if
prediction uses them. To go back to one, register the Docker predictor, change `run` in
`../workflow/service_manifest_<scenario>_prediction.json` and raise the service's version: an
uploaded version cannot be changed.

Each `service_manifest.json` here is a copy of that service under its own name, for
`benchmarks/rust_port/sbml_e2e.py`. The demo does not register it: a user enrolled in both would get
two predictions per meal, written to the same terms.

## Which services run what

With `./start_demo.sh --rust` everything is SBML: the calibrate + accumulate services are registered
from `../workflow/service_manifest_<scenario>_sbml.json` (version 1.1.0), and no EDES image is built.
The Python services cannot fit or take a list of meals, so without `--rust` those services stay on
version 1.0.0 and its containers. An uploaded version stays active, so change between the two with
`--clean`.

## How it is checked

`reference/*.json` holds cases computed by `tools/generate_reference.jl`, which includes
`src/model.jl` and integrates the Julia functions themselves. The runners are tested against them,
within 1e-5 relative (the day curves on Rust only). The Rust tests also fit measurements read off the
Julia curves, and have to find the parameters those were made with:

```bash
cd code/rust && cargo test --release -p hdt-sbml
PYTHONPATH=code python -m pytest code/tests/test_sbml_reference_fixtures.py
```

Against the container's own recorded output (`../testoutput`), plasma glucose differs by at most
0.0006 mmol/L, which is the container solver's tolerance.

`tools/compare_with_container.py` gives the containers and the SBML versions the same input. On eight
fits (five container runs each) and nine days:

| | Largest difference |
|---|---|
| Day curve, glucose | 0.003 mmol/L |
| Day curve, insulin | 0.11 mU/L |
| Fitted glucose curve, against the best container run | 0.007 mmol/L |
| Findings that differ | none |

In the demo, the prediction tournament ranks the methods in the same order with either, for glucose
and for insulin. A day curve takes about 30 ms instead of 8 s. A fit on its own is faster than the
container (9 to 16 s, against 19 to 40 s), but it uses every processor: the three fits the demo
starts at the same moment took 27 to 41 s, against 18 to 29 s in containers (8 threads).

## Changing the model

`tools/build.py` writes both documents and the manifests. After changing an equation or constant in
`src/`, change it there too, then run both scripts:

```bash
pip install python-libsbml && python tools/build.py
julia tools/generate_reference.jl
```

## Two properties of EDES itself

Both hold for the Docker predictors too, and the SBML version keeps them.

- **Body weight has no effect.** `Vg` is 17 L divided by body weight, and the equations only ever use
  `Vg` multiplied by body weight.
- **Every patient starts from the same basal values, in the single-meal predictors.** They use the
  scenario's built-in
  example (6.1 mmol/L for cgm, 5.4 for ogtt3 and ogtt4, insulin 7.9 mU/L), not the patient's.

## Licence

The manifests say `NOASSERTION`, because neither this repository nor EDES_container states a licence.
Set `provenance.license` in `tools/build.py` once there is one. The model is from Maas et al. 2015,
[doi:10.1177/1932296814562607](https://doi.org/10.1177/1932296814562607), with the equations as in
[`EDES_Explained.pdf`](../EDES_Explained.pdf).
