# edes_universal_runner.jl
# Universal EDES runner for cgm, ogtt3, ogtt4 — estimate and predict modes.

project_dir = get(ENV, "EDES_PROJECT_DIR", @__DIR__)
import Pkg; Pkg.activate(project_dir)
if get(ENV, "EDES_AUTO_PKG", "1") == "1"
    Pkg.resolve(); Pkg.instantiate()
end

using OrdinaryDiffEqTsit5, JSON
import Optim

# CairoMakie is optional — stripped from production container images
const _PLOTS_ENABLED = try; eval(:(using CairoMakie)); true; catch; false; end

include(joinpath(@__DIR__, "src", "constants.jl"))
include(joinpath(@__DIR__, "src", "scenario.jl"))
include(joinpath(@__DIR__, "src", "model.jl"))
include(joinpath(@__DIR__, "src", "loss.jl"))
include(joinpath(@__DIR__, "src", "cli.jl"))
include(joinpath(@__DIR__, "src", "data_io.jl"))
include(joinpath(@__DIR__, "src", "metrics.jl"))
include(joinpath(@__DIR__, "src", "diagnoses.jl"))

cli        = parse_cli(ARGS)
input_dir  = get(ENV, "EDES_INPUT_DIR",  joinpath(@__DIR__, "inputs"))
output_dir = get(ENV, "EDES_OUTPUT_DIR", joinpath(@__DIR__, "outputs"))

# ── Helpers ───────────────────────────────────────────────────────────────────

function simulation_outputs(sol)
    t = collect(sol.t)
    return Dict(
        "plasma_glucose_sim"        => Dict("timestamps_min" => t, "values" => collect(sol[2, :])),
        "plasma_insulin_sim"        => Dict("timestamps_min" => t, "values" => collect(sol[3, :])),
        "gut_glucose_sim"           => Dict("timestamps_min" => t, "values" => collect(sol[1, :])),
        "interstitium_insulin_sim"  => Dict("timestamps_min" => t, "values" => collect(sol[4, :])),
    )
end

function run_ode(cfg, constants, params)
    prob = ODEProblem(edesode!, [0.0, cfg["Gb"], cfg["Ib"], 0.0], (0.0, 240.0), constants)
    return solve(prob, ode_solver,
                 p  = construct_parameters(params, constants, cfg),
                 u0 = [0.0, cfg["Gb"], cfg["Ib"], 0.0])
end

function latin_hypercube_sample(n::Int, lb::Vector{Float64}, ub::Vector{Float64})
    d   = length(lb)
    mat = Matrix{Float64}(undef, d, n)
    for i in 1:d
        perm     = sortperm(rand(n))
        mat[i, :] = lb[i] .+ (ub[i] - lb[i]) .* ((perm .- rand(n)) ./ n)
    end
    return mat
end

# ── PREDICT mode ──────────────────────────────────────────────────────────────
if cli.mode == "predict"
    input_json = joinpath(input_dir, "input.json")
    isfile(input_json) || error("Predict mode requires input.json at: $input_json")
    raw = JSON.parsefile(input_json)
    haskey(raw, "HDT-EDES-PARAMS") || error("Predict mode requires 'HDT-EDES-PARAMS' in input.json")

    predefined_params = parse_parameters_json(raw["HDT-EDES-PARAMS"], cli.scenario)
    cfg       = build_scenario_data(cli.scenario, nothing)
    constants = build_constants(cfg)

    if haskey(raw, "HDT-EDES-MEAL-DOSE")
        md = raw["HDT-EDES-MEAL-DOSE"]
        # The platform sends scalar inputs already in model units: HDT-EDES-MEAL-DOSE
        # carries attributes.scale=1000, so the value arrives in mg (75 g → 75000),
        # matching the Dmeal slot (constants.jl: Dmeal = 75.0e3 mg). Use it directly —
        # do NOT multiply by 1000 again (that double-scaling blew the dose up 1000×).
        dose_mg = Float64(md isa AbstractDict ? md["value"] : md)
        constants[17] = dose_mg  # mg (Dmeal slot)
    end
    if haskey(raw, "29463-7")
        bw_block = raw["29463-7"]
        bw_val   = Float64(bw_block isa AbstractDict ? bw_block["value"] : bw_block)
        constants[18] = bw_val               # bw slot
        constants[14] = 17.0 / bw_val        # Vg = 17/bw slot
    end

    validate_params!(predefined_params, cfg)
    println("[INFO] Predict mode: scenario=$(cli.scenario)")

    sol = run_ode(cfg, constants, predefined_params)
    println("[OK] Simulation complete: $(length(sol.t)) time points")

    mkpath(output_dir)
    open(joinpath(output_dir, "output.json"), "w") do f
        write(f, JSON.json(simulation_outputs(sol), 2))
    end
    println("[OK] output.json saved")

    if cli.emit_image
        if _PLOTS_ENABLED
            image_name = isempty(cli.image_filename) ? "fig_$(cli.scenario)_predict.png" : cli.image_filename
            image_path = resolve_output_path(output_dir, image_name)
            fig = Figure(size = (500, 500))
            ax1 = Axis(fig[1, 1], xlabel = "Time [min]", ylabel = "mg",     title = "Gut Glucose")
            ax2 = Axis(fig[1, 2], xlabel = "Time [min]", ylabel = "mmol/L", title = "Plasma Glucose")
            ax3 = Axis(fig[2, 1], xlabel = "Time [min]", ylabel = "mU/L",   title = "Plasma Insulin")
            ax4 = Axis(fig[2, 2], xlabel = "Time [min]", ylabel = "mU/L",   title = "Interstitium Insulin")
            lines!(ax1, sol.t, sol[1, :], linewidth = 2, color = :navy)
            lines!(ax2, sol.t, sol[2, :], linewidth = 2, color = :navy)
            lines!(ax3, sol.t, sol[3, :], linewidth = 2, color = :navy)
            lines!(ax4, sol.t, sol[4, :], linewidth = 2, color = :navy)
            save(image_path, fig)
            println("[OK] Image saved: $image_path")
        else
            println("[WARN] -image requested but CairoMakie is not installed in this container. Skipping.")
        end
    end

    exit(0)
end

# ── CUMULATIVE mode (meal stacking) ───────────────────────────────────────────
if cli.mode == "cumulative"
    input_json = joinpath(input_dir, "input.json")
    isfile(input_json) || error("Cumulative mode requires input.json at: $input_json")
    raw = JSON.parsefile(input_json)
    haskey(raw, "HDT-EDES-PARAMS") || error("Cumulative mode requires 'HDT-EDES-PARAMS' in input.json")

    predefined_params = parse_parameters_json(raw["HDT-EDES-PARAMS"], cli.scenario)
    cfg       = build_scenario_data(cli.scenario, nothing)

    # Anchor the day on the patient's per-term basal(s) when supplied — the day's accumulation
    # rides on these setpoints (else the scenario's fasting Gb/Ib). Per-term MAP or legacy scalar;
    # see `apply_basal!` in data_io.jl.
    if haskey(raw, "HDT-EDES-MEAL-SEQUENCE") && raw["HDT-EDES-MEAL-SEQUENCE"] isa AbstractDict
        apply_basal!(cfg, get(raw["HDT-EDES-MEAL-SEQUENCE"], "basal", nothing))
    end

    # Build constants AFTER the basal override so the patient's basal is baked into the equations'
    # setpoints (constants[19]=Gb, constants[20]=Ib). Otherwise u0 (model.jl: [0, Gb, Ib, 0]) starts
    # at the patient basal while the params still carry the scenario default → t=0 is off-equilibrium
    # and the solve "snaps" toward the default, producing the unphysical negative insulin/Irem
    # startup spike. Keeping u0 and the setpoint consistent makes the day start flat at basal.
    constants = build_constants(cfg)

    # Verified meal sequence (grams → mg in parser). Fallback: a lone HDT-EDES-MEAL-DOSE
    # (already mg via scale=1000) becomes a single meal at clock 0, so cumulative subsumes predict.
    local meals, now_from_seq
    if haskey(raw, "HDT-EDES-MEAL-SEQUENCE")
        meals, now_from_seq = parse_meal_sequence_json(raw["HDT-EDES-MEAL-SEQUENCE"])
    elseif haskey(raw, "HDT-EDES-MEAL-DOSE")
        md = raw["HDT-EDES-MEAL-DOSE"]
        dose_mg = Float64(md isa AbstractDict ? md["value"] : md)   # already mg
        meals = Tuple{Float64,Float64}[(0.0, dose_mg)]
        now_from_seq = nothing
    else
        error("Cumulative mode requires 'HDT-EDES-MEAL-SEQUENCE' (or a single 'HDT-EDES-MEAL-DOSE')")
    end

    if haskey(raw, "29463-7")
        bw_block = raw["29463-7"]
        bw_val   = Float64(bw_block isa AbstractDict ? bw_block["value"] : bw_block)
        constants[18] = bw_val               # bw slot
        constants[14] = 17.0 / bw_val        # Vg = 17/bw slot
    end

    sampling_dt = cli.sampling_dt !== nothing ? cli.sampling_dt :
                  (haskey(raw, "HDT-EDES-SAMPLING-RESOLUTION") ?
                    Float64(raw["HDT-EDES-SAMPLING-RESOLUTION"] isa AbstractDict ?
                            raw["HDT-EDES-SAMPLING-RESOLUTION"]["value"] : raw["HDT-EDES-SAMPLING-RESOLUTION"]) : 5.0)
    sampling_dt > 0 || error("sampling resolution must be > 0")

    last_meal = maximum(m[1] for m in meals)
    horizon = cli.horizon !== nothing ? cli.horizon :
              (now_from_seq !== nothing ? now_from_seq : last_meal + 240.0)
    horizon > 0 || error("horizon must be > 0")
    all(m[1] <= horizon + 1e-9 for m in meals) || error("a meal clock_min exceeds the horizon")

    validate_params!(predefined_params, cfg)
    println("[INFO] Cumulative mode: scenario=$(cli.scenario), meals=$(length(meals)), horizon=$(horizon) min, dt=$(sampling_dt) min")

    sol = run_ode_cumulative(cfg, constants, predefined_params, meals, Float64(horizon), Float64(sampling_dt))
    println("[OK] Cumulative simulation complete: $(length(sol.t)) time points")

    mkpath(output_dir)
    open(joinpath(output_dir, "output.json"), "w") do f
        write(f, JSON.json(cumulative_outputs(sol, meals, horizon, sampling_dt), 2))
    end
    println("[OK] output.json saved")
    exit(0)
end

# ── ESTIMATE mode (default) ───────────────────────────────────────────────────

input_json_candidate = joinpath(input_dir, "input.json")
if isfile(input_json_candidate) && cli.data_file === nothing
    data_path = input_json_candidate
else
    fname     = cli.data_file === nothing ? default_data_filename(cli.scenario) : cli.data_file
    data_path = resolve_input_path(input_dir, fname)
end
println("[INFO] Loading data from: $data_path")

custom_data, _ = load_data_json(data_path, cli.scenario)   # always optimise; discard any supplied params
println("[INFO] Data loaded: $(size(custom_data)) matrix")

cfg       = build_scenario_data(cli.scenario, custom_data)
constants = build_constants(cfg)
data      = cfg["data"]

println("[INFO] Timepoints: $(data[1, :])")
println("[INFO] Glucose:    $(data[2, :])")
cfg["uses_insulin_data"] && println("[INFO] Insulin:    $(data[3, :])")

println("[INFO] Running Nelder-Mead optimisation ($(cfg["n_initial_guesses"]) initial guesses)…")
guesses  = latin_hypercube_sample(cfg["n_initial_guesses"], cfg["lb"], cfg["ub"])
prob_opt = ODEProblem(edesode!, [0.0, cfg["Gb"], cfg["Ib"], 0.0], (0.0, 240.0), constants)
payload  = (prob_opt, constants, data, cfg)
results  = Any[]
failed   = 0
for (i, guess) in enumerate(eachcol(guesses))
    (i == 1 || i % 50 == 0) && println("[INFO] Run $i/$(cfg["n_initial_guesses"])")
    try
        res = Optim.optimize(theta -> loss_universal(theta, payload), Vector(guess), Optim.NelderMead())
        isfinite(Optim.minimum(res)) ? push!(results, res) : (failed += 1)
    catch
        failed += 1
    end
end
println("[INFO] Optimisation: $(length(results)) successful / $(cfg["n_initial_guesses"]) runs")
isempty(results) && error("All optimisation runs failed for scenario $(cli.scenario).")

best         = results[argmin([Optim.minimum(r) for r in results])]
final_params = Optim.minimizer(best)
println("[OK] Best objective=$(Optim.minimum(best))")
for (n, v) in zip(cfg["param_names"], final_params)
    println("[RESULT] $n = $v")
end

sol = run_ode(cfg, constants, final_params)
println("[OK] Simulation complete: $(length(sol.t)) time points")

param_dict = Dict(n => v for (n, v) in zip(cfg["param_names"], final_params))

# ── Diagnoses and advices ─────────────────────────────────────────────────────

fasting_glucose = data[2, 1]
fasting_insulin = data[3, 1]
peak_glucose    = maximum(sol[2, :])
homa_ir         = (fasting_glucose * fasting_insulin) / 22.5

_diag(code, name, present, evidence) = Dict("ontology_term_code" => code, "name" => name, "present" => present, "evidence" => evidence)
_adv(code, name, active, msg)        = Dict("ontology_term_code" => code, "name" => name, "present" => active, "message" => active ? msg : "")

dx_t2d              = _diag("44054006",                           "Type 2 Diabetes Mellitus Risk",    peak_glucose >= 11.1,             "peak_glucose=$(round(peak_glucose, digits=2)) mmol/L")
dx_igt              = _diag("9414007",                            "Impaired Glucose Tolerance",       7.8 <= peak_glucose < 11.1,       "peak_glucose=$(round(peak_glucose, digits=2)) mmol/L")
dx_normal_glucose   = _diag("HDT-DIAG-NORMAL-GLUCOSE",           "Normal Glucose Regulation",        peak_glucose < 7.8 && fasting_glucose <= 6.1, "peak=$(round(peak_glucose,digits=2)), fasting=$(round(fasting_glucose,digits=2))")
dx_elevated_fasting = _diag("HDT-DIAG-ELEVATED-FASTING-GLUCOSE", "Elevated Fasting Glucose",         fasting_glucose > 6.1,            "fasting=$(round(fasting_glucose, digits=2)) mmol/L")
dx_ir               = _diag("HDT-DIAG-INSULIN-RESISTANCE",       "Insulin Resistance",               homa_ir > 3.0,                    "HOMA-IR=$(round(homa_ir, digits=2))")
dx_borderline_ir    = _diag("HDT-DIAG-BORDERLINE-IR",            "Borderline Insulin Resistance",    2.0 < homa_ir <= 3.0,             "HOMA-IR=$(round(homa_ir, digits=2))")
dx_normal_ir        = _diag("HDT-DIAG-NORMAL-IR",                "Normal Insulin Sensitivity",       homa_ir <= 2.0,                   "HOMA-IR=$(round(homa_ir, digits=2))")

# Beta-cell function: insulinogenic index only meaningful for OGTT (needs insulin time series)
dx_impaired_bcf = _diag("HDT-DIAG-IMPAIRED-BCF", "Impaired Beta-cell Function",  false, "not_applicable: requires OGTT4 insulin data")
dx_reduced_bcf  = _diag("HDT-DIAG-REDUCED-BCF",  "Reduced Beta-cell Function",   false, "not_applicable: requires OGTT4 insulin data")
dx_normal_bcf   = _diag("HDT-DIAG-NORMAL-BCF",   "Normal Beta-cell Function",    false, "not_applicable: requires OGTT4 insulin data")
if cli.scenario == "ogtt4" && cfg["uses_insulin_data"]
    t30_idx    = findfirst(t -> t >= 30, sol.t)
    if t30_idx !== nothing
        ins_30     = sol[3, t30_idx]
        glu_30     = sol[2, t30_idx]
        ins_idx    = (ins_30 - fasting_insulin) / max(glu_30 - fasting_glucose, 0.1)
        dx_impaired_bcf = _diag("HDT-DIAG-IMPAIRED-BCF", "Impaired Beta-cell Function", ins_idx < 0.2,        "insulinogenic_index=$(round(ins_idx, digits=3))")
        dx_reduced_bcf  = _diag("HDT-DIAG-REDUCED-BCF",  "Reduced Beta-cell Function",  0.2 <= ins_idx < 0.4, "insulinogenic_index=$(round(ins_idx, digits=3))")
        dx_normal_bcf   = _diag("HDT-DIAG-NORMAL-BCF",   "Normal Beta-cell Function",   ins_idx >= 0.4,       "insulinogenic_index=$(round(ins_idx, digits=3))")
    end
end

adv_monitor_glucose    = _adv("HDT-ADVICE-MONITOR-GLUCOSE",    "Increase Glucose Monitoring",        dx_igt["present"],          "Increase CGM frequency — impaired glucose tolerance detected.")
adv_reduce_carbs       = _adv("HDT-ADVICE-REDUCE-CARBS",       "Reduce Carbohydrate Intake",         dx_t2d["present"],          "Reduce dietary carbohydrate intake.")
adv_increase_activity  = _adv("HDT-ADVICE-INCREASE-ACTIVITY",  "Increase Physical Activity",         dx_igt["present"],          "Increase aerobic activity to improve glucose tolerance.")
adv_consult_hcp        = _adv("HDT-ADVICE-CONSULT-HCP",        "Consult Healthcare Provider",        dx_t2d["present"],          "Consult a healthcare provider for evaluation.")
adv_lifestyle_ir       = _adv("HDT-ADVICE-LIFESTYLE-IR",       "Lifestyle Intervention for IR",      dx_ir["present"],           "Structured lifestyle intervention to reduce insulin resistance.")
adv_beta_cell_followup = _adv("HDT-ADVICE-BETA-CELL-FOLLOWUP", "Beta-cell Function Follow-up",       dx_impaired_bcf["present"], "Schedule follow-up for beta-cell function assessment.")

# ── Write output.json ─────────────────────────────────────────────────────────

output_payload = merge(simulation_outputs(sol), Dict(
    "fitted_parameters"     => param_dict,
    "dx_igt"                => dx_igt,
    "dx_t2d"                => dx_t2d,
    "dx_normal_glucose"     => dx_normal_glucose,
    "dx_elevated_fasting"   => dx_elevated_fasting,
    "dx_insulin_resistance" => dx_ir,
    "dx_borderline_ir"      => dx_borderline_ir,
    "dx_normal_ir"          => dx_normal_ir,
    "dx_impaired_bcf"       => dx_impaired_bcf,
    "dx_reduced_bcf"        => dx_reduced_bcf,
    "dx_normal_bcf"         => dx_normal_bcf,
    "adv_monitor_glucose"   => adv_monitor_glucose,
    "adv_reduce_carbs"      => adv_reduce_carbs,
    "adv_increase_activity" => adv_increase_activity,
    "adv_consult_hcp"       => adv_consult_hcp,
    "adv_lifestyle_ir"      => adv_lifestyle_ir,
    "adv_beta_cell_followup" => adv_beta_cell_followup,
))

mkpath(output_dir)
output_json_path = joinpath(output_dir, "output.json")
open(output_json_path, "w") do f
    write(f, JSON.json(output_payload, 2))
end
println("[OK] output.json saved: $output_json_path")

if cli.emit_json
    json_name = isempty(cli.json_filename) ? "results_$(cli.scenario).json" : cli.json_filename
    json_path = resolve_output_path(output_dir, json_name)
    open(json_path, "w") do f
        write(f, JSON.json(output_payload, 2))
    end
    println("[OK] JSON saved: $json_path")
end

if cli.emit_image
    if _PLOTS_ENABLED
        image_name = isempty(cli.image_filename) ? "fig_$(cli.scenario)_curves.png" : cli.image_filename
        image_path = resolve_output_path(output_dir, image_name)
        fig = Figure(size = (500, 500))
        ax1 = Axis(fig[1, 1], xlabel = "Time [min]", ylabel = "mg",     title = "Gut Glucose")
        ax2 = Axis(fig[1, 2], xlabel = "Time [min]", ylabel = "mmol/L", title = "Plasma Glucose")
        ax3 = Axis(fig[2, 1], xlabel = "Time [min]", ylabel = "mU/L",   title = "Plasma Insulin")
        ax4 = Axis(fig[2, 2], xlabel = "Time [min]", ylabel = "mU/L",   title = "Interstitium Insulin")
        lines!(ax1, sol.t, sol[1, :], linewidth = 2, color = :navy)
        lines!(ax2, sol.t, sol[2, :], linewidth = 2, color = :navy)
        lines!(ax3, sol.t, sol[3, :], linewidth = 2, color = :navy)
        lines!(ax4, sol.t, sol[4, :], linewidth = 2, color = :navy)
        scatter!(ax2, data[1, :], data[2, :], color = :red, markersize = 5, label = "Data")
        cfg["uses_insulin_data"] && scatter!(ax3, data[1, :], data[3, :], color = :red, markersize = 5)
        axislegend(ax2)
        save(image_path, fig)
        println("[OK] Image saved: $image_path")
    else
        println("[WARN] -image requested but CairoMakie is not installed in this container. Skipping.")
    end
end
