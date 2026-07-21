# src/data_io.jl
# Data loading and parameter parsing from JSON

function parse_parameters_json(raw_params, scenario::String)
    names = expected_param_names(scenario)

    if raw_params isa AbstractVector
        vals = Float64.(raw_params)
    elseif raw_params isa AbstractDict
        vals = Float64[]
        for n in names
            haskey(raw_params, n) || error("parameters JSON is missing key '$n'")
            push!(vals, Float64(raw_params[n]))
        end
    else
        error("'parameters' must be either a JSON array or object")
    end

    length(vals) == length(names) || error("Scenario '$scenario' expects $(length(names)) parameters, got $(length(vals)).")
    any(!isfinite, vals) && error("parameters contains non-finite values")
    return vals
end

function load_data_json(filepath::String, scenario_hint::String)
    !isfile(filepath) && error("Data file not found: $filepath")

    content = JSON.parsefile(filepath)

    # Support input formats:
    #   OGTT panel format    – the OGTT (SNOMED 113076002) arrives as ONE nested object
    #                          keyed by member analyte code (the platform sends this for OGTT)
    #   HDT ontology format  – flat keys are ontology term codes (platform sends this for CGM)
    #   Native EDES format   – keys are "time" / "glucose" / "insulin" (local dev)
    if haskey(content, "113076002")
        # --- OGTT panel format: nested inspection of the grouped observation ---
        # The model is handed the whole OGTT panel; dig in and validate that the expected
        # member variables (plasma glucose 14749-6, plasma insulin 20448-7) are present and
        # are proper time series before using them.
        panel = content["113076002"]
        panel isa AbstractDict || error("OGTT panel '113076002' must be an object of member analytes")
        haskey(panel, "14749-6") || error("OGTT panel '113076002' is missing plasma glucose member '14749-6'")
        haskey(panel, "20448-7") || error("OGTT panel '113076002' is missing plasma insulin member '20448-7'")
        glucose_ts = panel["14749-6"]
        insulin_ts = panel["20448-7"]
        (glucose_ts isa AbstractDict && haskey(glucose_ts, "timestamps_min") && haskey(glucose_ts, "values")) ||
            error("OGTT panel member '14749-6' (plasma glucose) must be a time series with 'timestamps_min' and 'values'")
        (insulin_ts isa AbstractDict && haskey(insulin_ts, "timestamps_min") && haskey(insulin_ts, "values")) ||
            error("OGTT panel member '20448-7' (plasma insulin) must be a time series with 'timestamps_min' and 'values'")
        time_data    = vec(glucose_ts["timestamps_min"])
        glucose_data = vec(glucose_ts["values"])
        insulin_data = vec(insulin_ts["values"])

        params_from_json = nothing
        if haskey(content, "HDT-EDES-PARAMS")
            params_from_json = parse_parameters_json(content["HDT-EDES-PARAMS"], scenario_hint)
        end
    elseif haskey(content, "14749-6")
        # --- HDT ontology format ---
        glucose_ts   = content["14749-6"]
        time_data    = vec(glucose_ts["timestamps_min"])
        glucose_data = vec(glucose_ts["values"])

        if !haskey(content, "20448-7")
            # OGTT panels always carry a plasma-insulin curve; the CGM session has no
            # insulin member, so fall back to a fasting default (same as the native
            # format's `fasting_insulin` default) rather than erroring.
            scenario_hint in ["ogtt3", "ogtt4"] &&
                error("Scenario '$scenario_hint' requires '20448-7' (insulin) in input")
            insulin_data = [7.9; zeros(length(time_data) - 1)]
        else
            ins_block = content["20448-7"]
            if haskey(ins_block, "timestamps_min")
                # Time series format (ogtt3/ogtt4)
                insulin_data = vec(ins_block["values"])
            else
                # Scalar fasting insulin format (cgm)
                if scenario_hint in ["ogtt3", "ogtt4"]
                    error("Scenario '$scenario_hint' requires '20448-7' to be a time series (with timestamps_min and values)")
                end
                fasting_ins = Float64(ins_block["value"])
                insulin_data = [fasting_ins; zeros(length(time_data) - 1)]
            end
        end

        params_from_json = nothing
        if haskey(content, "HDT-EDES-PARAMS")
            params_from_json = parse_parameters_json(content["HDT-EDES-PARAMS"], scenario_hint)
        end
    else
        # --- Native EDES format ---
        haskey(content, "time")    || error("JSON data must contain 'time' array")
        haskey(content, "glucose") || error("JSON data must contain 'glucose' array")

        time_data    = vec(content["time"])
        glucose_data = vec(content["glucose"])

        if scenario_hint in ["ogtt3", "ogtt4"]
            haskey(content, "insulin") ||
                error("Scenario '$scenario_hint' requires 'insulin' array in JSON")
            insulin_data = vec(content["insulin"])
        else
            insulin_data = get(content, "insulin", nothing)
            if insulin_data === nothing
                fasting_ins = get(content, "fasting_insulin", 7.9)
                insulin_data = [fasting_ins; zeros(length(time_data) - 1)]
            else
                insulin_data = vec(insulin_data)
            end
        end

        params_from_json = nothing
        if haskey(content, "parameters")
            params_from_json = parse_parameters_json(content["parameters"], scenario_hint)
        end
    end

    # Validate sizes and values
    length(time_data) == length(glucose_data) || error("time and glucose arrays must have equal length")
    length(time_data) == length(insulin_data) || error("time and insulin arrays must have equal length")
    length(time_data) >= 3 || error("Must have at least 3 data points")
    all(isfinite, time_data)    || error("time contains non-finite values")
    all(isfinite, glucose_data) || error("glucose contains non-finite values")
    all(isfinite, insulin_data) || error("insulin contains non-finite values")

    return convert(Matrix{Float64}, [time_data'; glucose_data'; insulin_data']), params_from_json
end

function parse_meal_sequence_json(raw)
    # HDT-EDES-MEAL-SEQUENCE = { "meals": [ {clock_min, dose}, ... ], "now_min": <opt> }
    # CONTRACT: meal `dose` is in GRAMS (the human/food-log unit). We convert g→mg here
    # to match the model's Dmeal slot (mg). The platform must pass raw grams in the
    # sequence (do NOT apply the single-dose `scale:1000` per element).
    raw isa AbstractDict || error("HDT-EDES-MEAL-SEQUENCE must be an object")
    haskey(raw, "meals") || error("HDT-EDES-MEAL-SEQUENCE requires a 'meals' array")
    meals_raw = raw["meals"]
    meals_raw isa AbstractVector || error("'meals' must be an array")

    meals = Tuple{Float64, Float64}[]
    for m in meals_raw
        m isa AbstractDict || error("each meal must be an object with 'clock_min' and 'dose'")
        haskey(m, "clock_min") || error("meal is missing 'clock_min'")
        haskey(m, "dose")      || error("meal is missing 'dose'")
        t = Float64(m["clock_min"])
        d = Float64(m["dose"])
        (isfinite(t) && isfinite(d)) || error("meal 'clock_min'/'dose' must be finite")
        t >= 0.0 || error("meal 'clock_min' must be >= 0")
        d > 0.0  || error("meal 'dose' must be > 0")
        push!(meals, (t, d * 1000.0))   # grams → mg
    end
    isempty(meals) && error("meal sequence is empty")
    issorted(meals, by = x -> x[1]) || error("meals must be in ascending 'clock_min' order")

    now_min = haskey(raw, "now_min") ? Float64(raw["now_min"]) : nothing
    return meals, now_min
end

function apply_basal!(cfg::Dict, basal)
    # Apply the platform's per-term basal to the scenario config's model setpoints. The platform
    # sends a per-term MAP { "14749-6": glucose_basal, "20448-7": insulin_basal } (glucose → Gb,
    # insulin → Ib — the same LOINC→analyte mapping `load_data_json` uses above); a bare scalar
    # is the legacy glucose-only form (→ Gb). Missing / non-finite entries stay at the scenario
    # default. Must run BEFORE `build_constants` so the ODE setpoints (constants[19]=Gb,
    # [20]=Ib) match u0 = [0, Gb, Ib, 0] and the day starts at equilibrium.
    if basal isa AbstractDict
        gb = get(basal, "14749-6", nothing)
        ib = get(basal, "20448-7", nothing)
        gb !== nothing && isfinite(Float64(gb)) && (cfg["Gb"] = Float64(gb))
        ib !== nothing && isfinite(Float64(ib)) && (cfg["Ib"] = Float64(ib))
    elseif basal !== nothing && isfinite(Float64(basal))
        cfg["Gb"] = Float64(basal)   # legacy scalar → glucose setpoint
    end
    return cfg
end

function load_ontology(path::String)
    isfile(path) || error("ontology.json not found at: $path")
    return JSON.parsefile(path)
end
