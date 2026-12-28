# tools/generate_reference.jl
# What the SBML documents are checked against: the trajectories of the Julia model itself.
#
#     julia services/edes_service/sbml/tools/generate_reference.jl
#
# This includes ../../src/model.jl and integrates `edesode!` with the constants, parameter
# order and overrides of `edes_universal_runner.jl -mode predict`, so the reference owes nothing
# to the SBML version. It needs Julia only. The integrator is classical Runge-Kutta on a fine
# fixed grid rather than the runner's Tsit5, whose default tolerance (1e-3) is the largest error
# in the container's own answers and too coarse to check anything against.

struct Tsit5 end    # model.jl names its solver at load time; nothing here uses it.

const SERVICE = normpath(joinpath(@__DIR__, "..", ".."))
const OUT = normpath(joinpath(@__DIR__, "..", "reference"))
include(joinpath(SERVICE, "src", "constants.jl"))
include(joinpath(SERVICE, "src", "scenario.jl"))
include(joinpath(SERVICE, "src", "model.jl"))

const NAMES = ("gut_glucose_sim", "plasma_glucose_sim", "plasma_insulin_sim", "interstitium_insulin_sim")
const SAMPLES = [0, 1, 5, 15, 30, 45, 60, 90, 120, 150, 180, 240]   # minutes, and grid indices

# One step of the clock per output minute. The meal's t^0.4 is not smooth at t = 0, so the first
# minute is integrated in s with t = s^5, where it is.
function trajectory(p, u0, n)
    u, out = copy(u0), [copy(u0)]
    du = similar(u)
    f(u, t) = (edesode!(du, u, p, t); copy(du))
    function rk4!(g, a, b, n)
        h = (b - a) / n
        for i in 0:(n - 1)
            x = a + i * h
            a1 = g(u, x); a2 = g(u + h / 2 * a1, x + h / 2)
            a3 = g(u + h / 2 * a2, x + h / 2); a4 = g(u + h * a3, x + h)
            u .+= h / 6 * (a1 + 2a2 + 2a3 + a4)
        end
    end
    rk4!((u, s) -> 5s^4 * f(u, s^5), 0.0, 1.0, 5n)
    push!(out, copy(u))
    for m in 1:239
        rk4!(f, Float64(m), Float64(m + 1), n)
        push!(out, copy(u))
    end
    return reduce(hcat, out)
end

# The predict branch of edes_universal_runner.jl.
function predict(scenario, theta, dose, weight, n)
    cfg = build_scenario_data(scenario, nothing)
    constants = build_constants(cfg)
    if dose !== nothing
        constants[17] = dose
    end
    if weight !== nothing
        constants[18] = weight
        constants[14] = 17.0 / weight
    end
    p = construct_parameters(theta, constants, cfg)
    return cfg, p, trajectory(p, [0.0, cfg["Gb"], cfg["Ib"], 0.0], n)
end

# Fitted parameters: testinput/test_data_*_with_params.json.
const FITTED = Dict(
    "cgm" => [0.00880779075272941, 0.00955640649315587, 5.0, 0.0206730458249846, 25.04999999999984],
    "ogtt3" => [0.015267477934545208, 0.050921296545794935, 1.5531234642813734, 0.010000000000000002, 0.20032085650634182],
    "ogtt4" => [0.014518160037517042, 0.05188548641056432, 1.5308380035708968, 5.5327535782440815, 0.010000000000000002, 0.1697258921293979])

function cases(scenario)
    fit = FITTED[scenario]
    with(changes...) = (v = copy(fit); for (i, x) in changes; v[i] = x; end; v)
    list = [
        ("fitted_defaults", "The fitted patient; dose and body weight take their defaults", fit, nothing, nothing),
        ("fitted_30g_55kg", "A small meal, a light patient", fit, 30000.0, 55.0),
        ("fitted_150g_110kg", "The largest dose the platform offers, a heavy patient", fit, 150000.0, 110.0),
        ("fast_emptying_100g", "k1 at its upper bound", with(1 => 0.1), 100000.0, 80.0),
        ("slow_emptying", "k1 at its lower bound", with(1 => 0.001), 75000.0, 70.0),
        ("insulin_resistant_120g", "k5 and k6 at their lower bounds: glucose far above the renal threshold",
         with(2 => 0.001, 3 => 0.5), 120000.0, 90.0),
        ("insulin_sensitive", "k5 at its upper bound", with(2 => 0.15), 75000.0, 70.0),
    ]
    if scenario == "ogtt4"
        push!(list, ("no_first_phase", "k8 at its lower bound", with(4 => 0.1), 75000.0, 70.0))
        push!(list, ("strong_first_phase", "k8 at its upper bound", with(4 => 25.0), 75000.0, 70.0))
    end
    return list
end

# JSON.jl is a package, and this script needs none.
json(x::AbstractString) = "\"" * x * "\""
json(x::Real) = string(x)
json(x::AbstractVector) = "[" * join(json.(x), ", ") * "]"
function json_object(pairs, indent)
    pad = " "^indent
    body = join((pad * "  " * json(k) * ": " * (v isa Vector{<:Pair} ? json_object(v, indent + 2) :
                 v isa Vector{<:Vector{<:Pair}} ? "[\n" * join((pad * "    " * json_object(e, indent + 4) for e in v), ",\n") * "\n" * pad * "  ]" :
                 json(v)) for (k, v) in pairs), ",\n")
    return isempty(pairs) ? "{}" : "{\n" * body * "\n" * pad * "}"
end

digest(row, times = 0.0:240.0, samples = SAMPLES) = Pair{String,Any}[
    "point_count" => length(row), "t_first" => times[1], "t_last" => times[end],
    "value_min" => minimum(row), "value_max" => maximum(row), "value_sum" => sum(row),
    "samples" => [Pair{String,Any}["index" => i, "t_min" => times[i + 1], "value" => row[i + 1]] for i in samples]]

# The cumulative branch of edes_universal_runner.jl, on the same fine grid. The clock is cut at
# every output time and meal, and each stretch that starts at a meal is integrated as above.
function day(scenario, theta, meals, times, gb, ib, n)
    cfg = build_scenario_data(scenario, nothing)
    gb === nothing || (cfg["Gb"] = gb)
    ib === nothing || (cfg["Ib"] = ib)
    p = construct_parameters(theta, build_constants(cfg), cfg)
    rhs! = make_cumulative_rhs(meals)
    u = [0.0, cfg["Gb"], cfg["Ib"], 0.0]
    du = similar(u)
    f(u, t) = (rhs!(du, u, p, t); copy(du))
    function rk4!(g, a, b, n)
        h = (b - a) / n
        for i in 0:(n - 1)
            x = a + i * h
            a1 = g(u, x); a2 = g(u + h / 2 * a1, x + h / 2)
            a3 = g(u + h / 2 * a2, x + h / 2); a4 = g(u + h * a3, x + h)
            u .+= h / 6 * (a1 + 2a2 + 2a3 + a4)
        end
    end
    onsets = first.(meals)
    cuts = sort(unique(vcat(times, onsets)))
    out = [copy(u)]
    for (a, b) in zip(cuts[1:end-1], cuts[2:end])
        if a in onsets
            rk4!((u, s) -> 5s^4 * f(u, a + s^5), 0.0, (b - a)^0.2, 5n)
        else
            rk4!(f, a, b, n)
        end
        b in times && push!(out, copy(u))
    end
    return p, reduce(hcat, out)
end

# name, description, [(clock_min, grams)], now_min, basal glucose, basal insulin
const DAYS = [
    ("one_meal", "One meal, read until four hours after it", [(0.0, 75.0)], nothing, nothing, nothing),
    ("three_meals_own_basal", "Three meals on the person's own resting levels; the end is off the 5-minute grid",
     [(0.0, 60.0), (270.5, 45.0), (640.0, 90.0)], 881.5, 5.1, 6.2),
    ("two_at_once", "Two meals logged at the same moment, a third soon after", [(0.0, 20.0), (0.0, 35.0), (30.0, 50.0)], 270.0, 5.8, nothing),
    ("every_slot", "As many meals as the document has room for", [(i * 31.0, 10.0 + i) for i in 0.0:23.0], 953.0, nothing, nothing)]

mkpath(OUT)
for scenario in ("cgm", "ogtt3", "ogtt4")
    slug = "edes-$scenario-predictor-sbml"
    names = expected_param_names(scenario)
    entries = Vector{Pair{String,Any}}[]
    for (name, description, theta, dose, weight) in cases(scenario)
        cfg, p, u = predict(scenario, theta, dose, weight, 400)
        _, _, coarse = predict(scenario, theta, dose, weight, 200)
        own = maximum(abs.(u - coarse) ./ (1e-6 .+ abs.(u)))
        own < 1e-6 || error("$slug/$name: halving the step moves the reference by $own")
        println(rpad("$slug/$name", 55), "own error ", round(own, sigdigits = 2),
                "  peak glucose ", round(maximum(u[2, :]), digits = 2))
        inputs = Pair{String,Any}["HDT-EDES-PARAMS" => Pair{String,Any}[n => v for (n, v) in zip(names, theta)]]
        # A person's stored scalars arrive wrapped as {"value": …}, a direct request's as numbers.
        scalar(v) = name == "fitted_150g_110kg" ? Pair{String,Any}["value" => v] : v
        dose === nothing || push!(inputs, "HDT-EDES-MEAL-DOSE" => scalar(dose))
        weight === nothing || push!(inputs, "29463-7" => scalar(weight))
        push!(entries, Pair{String,Any}[
            "name" => name, "description" => description, "inputs" => inputs,
            "resolved_targets" => Pair{String,Any}["k1" => p[1], "k5" => p[5], "k6" => p[6], "k8" => p[8],
                                                   "Dmeal" => p[21], "BW" => p[22], "Gb" => p[23], "Ib" => p[24]],
            "scalars" => Pair{String,Any}[],
            "series" => Pair{String,Any}[NAMES[i] => digest(u[i, :]) for i in (2, 3, 1, 4)]])
    end
    fixture = Pair{String,Any}[
        "slug" => slug,
        "generator" => "tools/generate_reference.jl: edesode! of src/model.jl, fixed-step RK4",
        "tolerance" => Pair{String,Any}[
            "scalar_absolute" => 1e-6, "scalar_relative" => 1e-5,
            "series_absolute" => 1e-6, "series_relative" => 1e-5,
            "comparison_rule" => "|ref - got| <= absolute + relative * |ref|"],
        "cases" => entries]
    write(joinpath(OUT, "$slug.json"), json_object(fixture, 0) * "\n")

    slug = "edes-$scenario-cumulative-sbml"
    entries = Vector{Pair{String,Any}}[]
    for (name, description, meals, now, gb, ib) in DAYS
        horizon = now === nothing ? meals[end][1] + 240.0 : now
        times = collect(0.0:5.0:horizon)
        times[end] < horizon && push!(times, horizon)
        mg = Tuple{Float64,Float64}[(t, 1000d) for (t, d) in meals]
        p, u = day(scenario, FITTED[scenario], mg, times, gb, ib, 400)
        _, coarse = day(scenario, FITTED[scenario], mg, times, gb, ib, 200)
        own = maximum(abs.(u - coarse) ./ (1e-6 .+ abs.(u)))
        own < 1e-6 || error("$slug/$name: halving the step moves the reference by $own")
        println(rpad("$slug/$name", 55), "own error ", round(own, sigdigits = 2),
                "  peak glucose ", round(maximum(u[2, :]), digits = 2))
        basal = Pair{String,Any}[]
        gb === nothing || push!(basal, "14749-6" => gb)
        ib === nothing || push!(basal, "20448-7" => ib)
        sequence = Pair{String,Any}["meals" => [Pair{String,Any}["clock_min" => t, "dose" => d] for (t, d) in meals]]
        now === nothing || push!(sequence, "now_min" => now)
        isempty(basal) || push!(sequence, "basal" => basal)
        samples = unique(vcat(0:12:(length(times) - 1), length(times) - 1))
        push!(entries, Pair{String,Any}[
            "name" => name, "description" => description,
            "inputs" => Pair{String,Any}["HDT-EDES-PARAMS" => Pair{String,Any}[n => v for (n, v) in zip(names, FITTED[scenario])],
                                         "HDT-EDES-MEAL-SEQUENCE" => sequence],
            "resolved_targets" => Pair{String,Any}["Gb" => p[23], "Ib" => p[24]],
            "scalars" => Pair{String,Any}[],
            "series" => Pair{String,Any}["cumulative_$(k)_sim" => digest(u[i, :], times, samples)
                                         for (k, i) in (("glucose", 2), ("insulin", 3), ("gut", 1), ("irem", 4))]])
    end
    fixture = Pair{String,Any}[
        "slug" => slug,
        "generator" => "tools/generate_reference.jl: make_cumulative_rhs of src/model.jl, fixed-step RK4",
        "tolerance" => fixture[3][2],
        "cases" => entries]
    write(joinpath(OUT, "$slug.json"), json_object(fixture, 0) * "\n")
end
