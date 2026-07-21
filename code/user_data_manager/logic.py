from typing import Any, Optional

# Generic model-run helpers: input assembly, required-input gating, and workflow firing.
# The VVUQ tournament (prediction writeback, scoring, overlay, predictor triggering) lives
# in its own module — user_data_manager/vvuq.py — and reuses the helpers below.


def wrap_output_value(val: Any, dt_name: str) -> Optional[dict]:
    """Wrap a model output value in the correct JSONB shape for the given DataType."""
    if dt_name == "SCALAR":
        if isinstance(val, (int, float)):
            return {"v": float(val)}
        if isinstance(val, dict) and "v" in val:
            return val
    elif dt_name == "TIME_SERIES":
        if isinstance(val, list):
            return {"series": val}
        if isinstance(val, dict):
            return val
    elif dt_name == "CATEGORICAL":
        if isinstance(val, str):
            return {"v": val}
        if isinstance(val, dict) and "v" in val:
            return val
    elif dt_name == "BOOLEAN":
        if isinstance(val, bool):
            return {"v": val}
        if isinstance(val, dict) and "v" in val:
            return val
        # A diagnosis output arrives as {"present": bool}; store it as a BOOLEAN value so a
        # diagnosis is a first-class observation (data-model v2 §1: diagnoses are value terms).
        if isinstance(val, dict) and "present" in val:
            return {"v": bool(val["present"])}
    if isinstance(val, dict):
        return val
    if isinstance(val, (int, float)):
        return {"v": float(val)}
    return None


def _is_bundle(t) -> bool:
    """A reusable parameter/state bundle handed between models — fetched whole, gated by a
    prior run, exempt from scalar pre-fill. Two forms, treated identically here: a conceptual
    term with no operational kind (legacy), OR a BUNDLE-typed observable (the fitted-param
    bundle is now a value_term with data_type=BUNDLE, stored as an Observation but consumed
    like the old bundle)."""
    return (not t.get("operational_type")) or (t.get("data_type") or "").upper() == "BUNDLE"


def _assemble_inputs(repo, user_id: str, input_terms: list,
                     bundles: Optional[dict] = None,
                     group_series: Optional[dict] = None) -> dict:
    """Build a model's input payload (keyed by ontology term code).

    Model-agnostic: the value of each input is chosen by the term's **data_type**
    and **attributes** (declared in the ontology), never by matching the term code
    string or model name. The same logic serves any model — EDES or otherwise.

      CONCEPT          → a reusable bundle a prior model produced (a parameter/state
                         hand-off), supplied by the caller in `bundles[code]`.
      grouped member   → a {timestamps_min, values} curve reconstructed from the
                         observation group. A panel (e.g. an OGTT) composes repeated
                         draws of an analyte into a time series, so a member with
                         MULTIPLE draws (or one explicitly declared TIME_SERIES) is
                         handed over as its full curve — even when the analyte's own
                         data_type is SCALAR (each single draw is one scalar
                         observation). This is what a panel-consuming model reads (the
                         EDES estimator wants the glucose/insulin curves, not their last
                         point). A single-draw member (e.g. the consumed dose) is a
                         scalar.
      TIME_SERIES      → only fabricated from a group; never synthesised from a lone
                         scalar telemetry value (omitted if no grouped data).
      SCALAR           → latest telemetry, else the term's attributes.default;
                         serialized {value: v × attributes.scale} — the same contract
                         the frontend's input registry uses.
      CATEGORICAL/     → latest telemetry, else attributes.default (verbatim).
      BOOLEAN
    """
    bundles = bundles or {}
    group_series = group_series or {}
    inputs: dict = {}
    for term in input_terms:
        code = term["code"]
        attrs = term.get("attributes") or {}
        data_type = (term.get("data_type") or "SCALAR").upper()
        # Route on the term's operational kind (§1 / C2), the single source of truth — NOT its
        # term_class (a panel was historically mis-classed STRUCTURAL) nor a 'CONCEPT' data_type.
        op_type = (term.get("operational_type") or "").upper()

        if op_type == "PANEL":
            # A panel input (e.g. an OGTT — SNOMED 113076002): hand the model the whole
            # group as ONE nested object keyed by member ontology code, so a panel-consuming
            # model does its own nested inspection (the EDES OGTT estimator reads the
            # glucose/insulin curves from inside the panel). Members are the group's
            # reconstructed series; absent a group there is nothing to hand over.
            if group_series:
                inputs[code] = {
                    mc: {"timestamps_min": s.get("timestamps_min"), "values": s.get("values")}
                    for mc, s in group_series.items()
                }
            continue

        grouped = group_series.get(code)
        if _is_bundle(term):
            # A reusable parameter/state bundle a prior model produced (a legacy CONCEPT
            # hand-off, or a BUNDLE-typed observable), supplied by the caller in bundles[code].
            if bundles.get(code) is not None:
                inputs[code] = bundles[code]
        elif grouped and (len(grouped.get("values") or []) > 1 or data_type == "TIME_SERIES"):
            # A grouped panel member that is a curve — multiple draws of the analyte,
            # or a term explicitly declared TIME_SERIES — is handed over in full,
            # regardless of the analyte's own SCALAR data_type (each draw is one scalar
            # observation, but the panel composes them into the series the model reads,
            # e.g. the EDES estimator's glucose/insulin curves). A single-point member
            # (e.g. the consumed dose) falls through to scalar handling below.
            inputs[code] = {
                "timestamps_min": grouped["timestamps_min"],
                "values": grouped["values"],
            }
        elif data_type == "TIME_SERIES":
            pass  # not grouped and never fabricated from a lone scalar
        else:
            v = (grouped["values"][-1] if grouped and grouped.get("values")
                 else repo.get_latest_telemetry_value(user_id, code))
            if v is None:
                v = attrs.get("default")
            if v is not None:
                if data_type == "SCALAR":
                    inputs[code] = {"value": v * (attrs.get("scale") or 1)}
                else:
                    inputs[code] = v
    return inputs


def _missing_required(input_terms: list, inputs: dict) -> list:
    """Required input term codes that the assembled payload does not satisfy.

    CONCEPT inputs (reusable bundles) are exempt — their presence is gated earlier
    by bundle resolution / the workflow's own coalesce, not by pre-filling here.
    A model is not fired while any required (non-CONCEPT) input is missing, so a
    model that needs a real curve never fires on a lone scalar (e.g. a CGM estimator
    does not fire on a single glucose draw until a session group exists)."""
    missing = []
    for t in input_terms:
        if not t.get("is_required"):
            continue
        # Reusable bundles (CONCEPT hand-off or BUNDLE-typed) are exempt — their presence is
        # gated by bundle resolution / the workflow coalesce, not by scalar pre-fill.
        if _is_bundle(t):
            continue
        if t["code"] not in inputs:
            missing.append(t["code"])
    return missing


def _fire_workflow(repo, produce_fn, pending_workflows: dict, user_id: str,
                   executable_id: str, inputs: dict, trigger_reason: str) -> Optional[dict]:
    """Resolve a service's active workflow and enqueue a run. Returns a fired-record,
    or None when the name is not a runnable service (no active workflow)."""
    service_version_id, workflow_definition = repo.get_workflow_definition(executable_id)
    if not (service_version_id and workflow_definition):
        # The trigger subscription points at a service with no active workflow —
        # not runnable. Skip rather than relay a bare model (every run is a workflow).
        print(f"[user_data_manager] auto-trigger skipped: '{executable_id}' has no active "
              f"workflow_definition (trigger={trigger_reason})", flush=True)
        return None

    service_request_id = repo.create_service_request(service_version_id, user_id)
    pending_workflows[service_request_id] = {
        "user_id": user_id, "correlation_id": None, "executable_id": executable_id,
    }
    print(f"[user_data_manager] auto-trigger firing CWL: model={executable_id} "
          f"sr_id={service_request_id} trigger={trigger_reason}", flush=True)
    produce_fn({
        "service_request_id": service_request_id,
        "service_version_id": service_version_id,
        "workflow_definition": workflow_definition,
        "user_id": user_id,
        "inputs": inputs,
    })
    return {"triggered": True, "run_id": service_request_id, "trigger_model": executable_id}


def _resolve_bundles(repo, user_id: str, input_terms: list):
    """(bundles, ok) — resolve every CONCEPT input (a reusable parameter/state
    bundle) from the latest bundle a prior model produced for an OUTPUT term that is
    SAME_AS this input (pure ontology linkage; no model-specific term code matched).
    ok=False iff a *required* CONCEPT input has no bundle yet (so the model isn't
    fired prematurely)."""
    bundles, ok = {}, True
    for t in input_terms:
        # Reusable bundles: a legacy CONCEPT hand-off, or a BUNDLE-typed observable.
        if not _is_bundle(t):
            continue
        bundle = repo.get_input_bundle(user_id, t["code"])
        if bundle is not None:
            bundles[t["code"]] = bundle
        elif t.get("is_required"):
            ok = False
    return bundles, ok


def maybe_trigger_auto_simulation(repo, produce_fn, pending_workflows: dict,
                                   user_id: str, loinc_code: str,
                                   submitted_value: float) -> dict:
    """SINGLE_TERM path: fire enrolled models that listen on loinc_code.

    Used for scalar/event triggers (e.g. a food-log entry firing the predictor on
    the latest fitted params). OGTT estimation no longer flows through here — it is
    a GROUP_COMPLETE trigger (see maybe_trigger_group_completion)."""
    subscriptions = repo.get_trigger_subscriptions(user_id, loinc_code)
    print(f"[user_data_manager] auto-trigger check user={user_id} code={loinc_code} "
          f"subscriptions={len(subscriptions)}", flush=True)
    if not subscriptions:
        return {"triggered": False, "trigger_reason": "no_trigger_subscription"}

    fired = []
    for sub in subscriptions:
        executable_id = sub["executable_id"]
        service_version_id = str(sub["service_version_id"])

        input_terms = repo.get_service_input_terms(service_version_id)

        bundles, ok = _resolve_bundles(repo, user_id, input_terms)
        if not ok:
            print(f"[user_data_manager] auto-trigger skipped {user_id}/{executable_id}: "
                  f"required upstream bundle (e.g. calibration params) not available yet",
                  flush=True)
            continue

        inputs = _assemble_inputs(repo, user_id, input_terms, bundles=bundles)
        missing = _missing_required(input_terms, inputs)
        if not inputs or missing:
            print(f"[user_data_manager] auto-trigger skipped {user_id}/{executable_id}: "
                  f"{'missing required ' + ','.join(missing) if missing else 'no input data'}",
                  flush=True)
            continue

        rec = _fire_workflow(repo, produce_fn, pending_workflows, user_id,
                             executable_id, inputs, loinc_code)
        if rec:
            fired.append(rec)

    if not fired:
        return {"triggered": False, "trigger_reason": "no_params"}
    return fired[0]


def maybe_trigger_group_completion(repo, produce_fn, pending_workflows: dict,
                                   user_id: str, group_id: str,
                                   panel_term_code: str) -> dict:
    """GROUP_COMPLETE path: fire models whose trigger is this OGTT panel's
    completeness. Reconstructs the input curves from the group's scalar draws and
    fires once; the group's CONSUMED status is the idempotency guard."""
    subscriptions = repo.get_group_complete_subscriptions(user_id, panel_term_code)
    print(f"[user_data_manager] group-trigger check user={user_id} "
          f"panel={panel_term_code} group={group_id} subs={len(subscriptions)}", flush=True)
    if not subscriptions:
        return {"triggered": False, "trigger_reason": "no_group_subscription"}

    series = repo.get_group_series(group_id)
    fired = []
    for sub in subscriptions:
        executable_id = sub["executable_id"]
        service_version_id = str(sub["service_version_id"])
        input_terms = repo.get_service_input_terms(service_version_id)

        # A group-completion (calibration) run takes its curves from the group; any
        # CONCEPT bundle input is left unfilled here so the model fits from the data.
        inputs = _assemble_inputs(repo, user_id, input_terms, bundles=None,
                                  group_series=series)
        missing = _missing_required(input_terms, inputs)
        if not inputs or missing:
            print(f"[user_data_manager] group-trigger skipped {user_id}/{executable_id}: "
                  f"{'missing required ' + ','.join(missing) if missing else 'no input data'}",
                  flush=True)
            continue

        rec = _fire_workflow(repo, produce_fn, pending_workflows, user_id,
                             executable_id, inputs, f"group_complete:{panel_term_code}")
        if rec:
            fired.append(rec)

    # Consume the group once its triggers have been evaluated (subscriptions existed,
    # whether or not any fired) so a later draw into an already-complete group never
    # re-evaluates / re-fires. The no-subscription case returned early above without
    # consuming, leaving room for an estimator enrolled later to pick it up.
    repo.set_group_status(group_id, "CONSUMED")
    if fired:
        return fired[0]
    return {"triggered": False, "trigger_reason": "no_group_model"}
