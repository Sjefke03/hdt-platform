# test/runtests.jl
# Pure-Julia tests for the cumulative meal-stacking predictor (no Docker, fixed params).
# Run:  julia --project=. -e 'using Pkg; Pkg.test()'
#   or: julia --project=. test/runtests.jl

using Test
using OrdinaryDiffEqTsit5, JSON

const SRC = joinpath(@__DIR__, "..", "src")
include(joinpath(SRC, "constants.jl"))
include(joinpath(SRC, "scenario.jl"))
include(joinpath(SRC, "model.jl"))
include(joinpath(SRC, "data_io.jl"))

# Fixed ogtt3 params (k1,k5,k6,sigma_g,sigma_i) — avoids any optimisation in tests.
const PARAMS = [0.015, 0.05, 1.55, 0.01, 0.20]
const CFG = build_scenario_data("ogtt3", nothing)
const CONST = build_constants(CFG)
const GB = CFG["Gb"]
const D = 75000.0   # mg (= 75 g)

# Single-meal reference using the ORIGINAL edesode! (the predict path) over [0,H].
function predict_reference(dose_mg::Float64, horizon::Float64)
    c = copy(CONST)
    c[17] = dose_mg
    prob = ODEProblem(edesode!, [0.0, GB, CFG["Ib"], 0.0], (0.0, horizon), c)
    return solve(prob, ode_solver, p = construct_parameters(PARAMS, c, CFG),
                 u0 = [0.0, GB, CFG["Ib"], 0.0])
end

@testset "single-meal cumulative ≡ predict" begin
    # One meal at clock 0 should reproduce the original single-meal predict trajectory.
    sol_cum = run_ode_cumulative(CFG, CONST, PARAMS, [(0.0, D)], 240.0, 5.0)
    ref = predict_reference(D, 240.0)
    maxdiff = maximum(abs(sol_cum[2, k] - ref(sol_cum.t[k])[2]) for k in eachindex(sol_cum.t))
    @test maxdiff < 1e-2
end

@testset "carry-over is nonlinear (NOT shifted superposition)" begin
    # Meal 1 at 0, meal 2 at 60 — meal 2 lands on meal 1's elevated, non-fasting state.
    sol2 = run_ode_cumulative(CFG, CONST, PARAMS, [(0.0, D), (60.0, D)], 240.0, 5.0)
    sol1 = run_ode_cumulative(CFG, CONST, PARAMS, [(0.0, D)], 240.0, 5.0)

    g_at(sol, t) = sol(t)[2]
    # At meal-2 onset the patient is already non-fasting (meal 1 still acting).
    @test g_at(sol2, 60.0) > GB + 0.5
    @test g_at(sol2, 60.0) ≈ g_at(sol1, 60.0) atol = 1e-2   # before meal 2 bites, identical to single

    # Stacking raises the overall peak above a single meal's peak.
    @test maximum(sol2[2, :]) > maximum(sol1[2, :]) + 0.1

    # The 2nd meal's actual increment differs from a naive fasting-start shifted copy.
    actual_increment = g_at(sol2, 120.0) - g_at(sol1, 120.0)
    naive_increment  = g_at(sol1, 60.0) - GB        # meal-2 contribution if it started fasting
    @test abs(actual_increment - naive_increment) > 0.1
end

@testset "output contract / grid" begin
    H, dt = 480.0, 5.0
    sol = run_ode_cumulative(CFG, CONST, PARAMS, [(0.0, D), (240.0, D)], H, dt)
    out = cumulative_outputs(sol, [(0.0, D), (240.0, D)], H, dt)
    for k in ("cumulative_glucose_sim", "cumulative_insulin_sim", "cumulative_gut_sim", "cumulative_irem_sim")
        @test haskey(out, k)
        @test length(out[k]["timestamps_min"]) == length(out[k]["values"])
    end
    ts = out["cumulative_glucose_sim"]["timestamps_min"]
    @test ts[1] == 0.0
    @test ts[end] ≈ H atol = 1e-9
    @test issorted(ts)
    # Model no longer emits a unit; the platform stamps the term's canonical unit on write.
    @test !haskey(out["cumulative_glucose_sim"], "unit")
    @test length(out["meal_sequence_echo"]) == 2
end

@testset "meal-sequence parser" begin
    meals, now = parse_meal_sequence_json(Dict(
        "meals" => [Dict("clock_min" => 0, "dose" => 75), Dict("clock_min" => 240, "dose" => 60)],
        "now_min" => 600))
    @test length(meals) == 2
    @test meals[1] == (0.0, 75000.0)      # grams → mg
    @test meals[2] == (240.0, 60000.0)
    @test now == 600.0

    @test_throws ErrorException parse_meal_sequence_json(Dict("meals" => []))                       # empty
    @test_throws ErrorException parse_meal_sequence_json(Dict("meals" => [Dict("clock_min" => 60, "dose" => 50),
                                                                          Dict("clock_min" => 30, "dose" => 50)]))  # not ascending
    @test_throws ErrorException parse_meal_sequence_json(Dict("meals" => [Dict("clock_min" => 0, "dose" => -5)]))   # dose <= 0
    @test_throws ErrorException parse_meal_sequence_json(Dict("foo" => 1))                          # no meals key
end

@testset "basal-anchored day start" begin
    # The day's accumulation rides on the patient's basal (avg CGM lows), not fasting Gb.
    cfg_b = build_scenario_data("ogtt3", nothing)
    cfg_b["Gb"] = 6.2   # patient basal override
    sol = run_ode_cumulative(cfg_b, build_constants(cfg_b), PARAMS, [(0.0, D)], 240.0, 5.0)
    @test sol[2, 1] ≈ 6.2 atol = 1e-6     # series starts at basal
end

@testset "basal override: equilibrium start, no startup transient" begin
    # Guards the cumulative-startup fix: the runner must build constants AFTER overriding
    # cfg["Gb"] with the patient's CGM basal, so the ODE setpoint (constants[19]=Gb) matches
    # u0 (model.jl: [0, Gb, Ib, 0]). With a delayed first meal the pre-meal window must sit
    # flat at basal — no unphysical insulin/Irem spike, no negative values.
    basal, first_meal, H = 7.5, 550.0, 700.0   # basal ≠ ogtt3 default Gb (5.4) → large mismatch
    Ib = CFG["Ib"]
    # Flatness tolerances are at the solver's own precision (Tsit5 reltol 1e-3 / abstol 1e-6),
    # which is orders of magnitude below the O(0.1–10+) startup transient the bug produces.

    # CORRECT order: override Gb, THEN build constants → u0 and setpoint agree → flat start.
    cfg_ok = build_scenario_data("ogtt3", nothing); cfg_ok["Gb"] = basal
    sol_ok = run_ode_cumulative(cfg_ok, build_constants(cfg_ok), PARAMS, [(first_meal, D)], H, 5.0)
    pre = findall(t -> t < first_meal, sol_ok.t)
    @test all(abs(sol_ok[2, k] - basal) < 1e-2 for k in pre)   # glucose flat at the patient basal
    @test all(abs(sol_ok[3, k] - Ib)    < 2e-2 for k in pre)   # plasma insulin flat at basal Ib
    @test all(abs(sol_ok[4, k])         < 1e-3 for k in pre)   # interstitial insulin flat at 0 (no dip)

    # NEGATIVE CONTROL: the buggy order (constants baked with the default Gb, cfg overridden
    # afterwards) drifts off the basal setpoint at t=0 — the startup transient the fix removes.
    cfg_bug   = build_scenario_data("ogtt3", nothing)
    const_bug = build_constants(cfg_bug)          # baked with default Gb (5.4)
    cfg_bug["Gb"] = basal                         # override AFTER → u0 Gb ≠ setpoint Gb
    sol_bug   = run_ode_cumulative(cfg_bug, const_bug, PARAMS, [(first_meal, D)], H, 5.0)
    pre_bug   = findall(t -> t < first_meal, sol_bug.t)
    @test any(abs(sol_bug[2, k] - basal) > 0.1 for k in pre_bug)  # NOT flat — drifts toward default Gb
end

@testset "per-term basal map overrides Gb AND Ib (apply_basal!)" begin
    # The platform sends a per-term MAP {glucose→Gb, insulin→Ib}. Both must anchor: with a
    # delayed first meal the pre-meal window sits flat at the supplied Gb (glucose) AND Ib
    # (plasma insulin) — proving Ib is a real setpoint anchor, not just an initial condition.
    gb_pat, ib_pat, first_meal, H = 6.5, 10.0, 550.0, 700.0   # both ≠ ogtt3 defaults (5.4 / 7.9)
    cfg_map = build_scenario_data("ogtt3", nothing)
    apply_basal!(cfg_map, Dict("14749-6" => gb_pat, "20448-7" => ib_pat))
    @test cfg_map["Gb"] == gb_pat
    @test cfg_map["Ib"] == ib_pat
    sol = run_ode_cumulative(cfg_map, build_constants(cfg_map), PARAMS, [(first_meal, D)], H, 5.0)
    pre = findall(t -> t < first_meal, sol.t)
    @test all(abs(sol[2, k] - gb_pat) < 1e-2 for k in pre)   # glucose flat at the patient Gb
    @test all(abs(sol[3, k] - ib_pat) < 2e-2 for k in pre)   # plasma insulin flat at the patient Ib

    # legacy scalar → glucose only; Ib stays at the scenario default.
    cfg_sc = build_scenario_data("ogtt3", nothing)
    default_ib = cfg_sc["Ib"]
    apply_basal!(cfg_sc, 5.9)
    @test cfg_sc["Gb"] == 5.9
    @test cfg_sc["Ib"] == default_ib

    # nothing → untouched scenario defaults.
    cfg_none = build_scenario_data("ogtt3", nothing)
    g0, i0 = cfg_none["Gb"], cfg_none["Ib"]
    apply_basal!(cfg_none, nothing)
    @test cfg_none["Gb"] == g0 && cfg_none["Ib"] == i0
end

@testset "long-horizon robustness" begin
    meals = [(0.0, D), (300.0, 60000.0), (600.0, 90000.0), (720.0, 30000.0), (1000.0, 75000.0)]
    sol = run_ode_cumulative(CFG, CONST, PARAMS, meals, 1440.0, 5.0)
    @test sol.retcode == ReturnCode.Success
    g = sol[2, :]
    @test all(isfinite, g)
    @test all(x -> 2.0 < x < 30.0, g)   # physiologically plausible plasma glucose (mmol/L)
    @test all(x -> x >= -1e-6, sol[1, :])  # gut glucose non-negative
end
