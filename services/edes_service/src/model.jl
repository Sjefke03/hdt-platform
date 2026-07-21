# src/model.jl
# ODE model: build_constants, edesode!, construct_parameters, ode_solver

function build_constants(cfg::Dict)
    Vg = 17.0 / bw
    return [k2, k3, k4, k7, k9, k10, tau_i, tau_d, beta, Gren, EGPb, Km, f, Vg, c1, sigma, Dmeal, bw, cfg["Gb"], cfg["Ib"]]
end

function edesode!(du, u, p, t)
    Ggut, Gpl, Ipl, Irem = u
    k1, k2v, k3v, k4v, k5, k6, k7v, k8, k9v, k10v, tau_iv, tau_dv, betav, Grenv, EGPbv, Kmv, fv, Vgv, c1v, sigmav, Dmealv, bwv, Gbv, Ibv = p

    du[1] = sigmav * k1^sigmav * t^(sigmav - 1) * exp(-(k1 * t)^sigmav) * Dmealv - k2v * Ggut

    gliv = EGPbv - k3v * (Gpl - Gbv) - k4v * betav * Irem
    ggut = k2v * (fv / (Vgv * bwv)) * Ggut
    u_ii = EGPbv * ((Kmv + Gbv) / Gbv) * (Gpl / (Kmv + Gpl))
    u_id = k5 * betav * Irem * (Gpl / (Kmv + Gpl))
    u_ren = c1v / (Vgv * bwv) * (Gpl - Grenv) * (Gpl > Grenv)
    du[2] = gliv + ggut - u_ii - u_id - u_ren

    i_pnc = betav^(-1) * (k6 * (Gpl - Gbv) + (k7v / tau_iv) * Gbv + k8 * tau_dv * du[2])
    i_liv = k7v * Gbv * Ipl / (betav * tau_iv * Ibv)
    i_int = k9v * (Ipl - Ibv)
    du[3] = i_pnc - i_liv - i_int
    du[4] = i_int - k10v * Irem
end

function construct_parameters(theta::Vector{Float64}, constants::Vector{Float64}, cfg::Dict)
    if cfg["k8_mode"] == :fixed
        k1v = theta[1]
        k5v = theta[2]
        k6v = theta[3]
        k8v = cfg["k8_fixed"]
    else
        k1v = theta[1]
        k5v = theta[2]
        k6v = theta[3]
        k8v = theta[4]
    end

    k2v = constants[1]; k3v = constants[2]; k4v = constants[3]; k7v = constants[4]
    k9v = constants[5]; k10v = constants[6]; tau_iv = constants[7]; tau_dv = constants[8]
    betav = constants[9]; Grenv = constants[10]; EGPbv = constants[11]; Kmv = constants[12]
    fv = constants[13]; Vgv = constants[14]; c1v = constants[15]; sigmav = constants[16]
    Dmealv = constants[17]; bwv = constants[18]; Gbv = constants[19]; Ibv = constants[20]

    return [k1v, k2v, k3v, k4v, k5v, k6v, k7v, k8v, k9v, k10v, tau_iv, tau_dv, betav, Grenv, EGPbv, Kmv, fv, Vgv, c1v, sigmav, Dmealv, bwv, Gbv, Ibv]
end

# ── Cumulative (meal-stacking) RHS ─────────────────────────────────────────────
# Builds a right-hand side that superposes ONE Weibull gut-absorption kernel per
# meal, each anchored at its own clock time t_i (mg dose_i). Because the integrator
# advances a single uninterrupted trajectory over [0, horizon], meal i+1 starts from
# the state left by meals 1..i — the physiological "baseline for next meal" carry-over.
# Identical to `edesode!` except the single t=0 Dmeal kernel is replaced by the sum;
# the Dmeal slot in `p` is unused here (the meals are captured by the closure).
function make_cumulative_rhs(meals::Vector{Tuple{Float64,Float64}})
    function rhs!(du, u, p, t)
        Ggut, Gpl, Ipl, Irem = u
        k1, k2v, k3v, k4v, k5, k6, k7v, k8, k9v, k10v, tau_iv, tau_dv, betav, Grenv, EGPbv, Kmv, fv, Vgv, c1v, sigmav, Dmealv, bwv, Gbv, Ibv = p

        absorb = 0.0
        for (ti, dose) in meals
            tau = t - ti
            if tau > 0.0
                absorb += sigmav * k1^sigmav * tau^(sigmav - 1) * exp(-(k1 * tau)^sigmav) * dose
            end
        end
        du[1] = absorb - k2v * Ggut

        gliv = EGPbv - k3v * (Gpl - Gbv) - k4v * betav * Irem
        ggut = k2v * (fv / (Vgv * bwv)) * Ggut
        u_ii = EGPbv * ((Kmv + Gbv) / Gbv) * (Gpl / (Kmv + Gpl))
        u_id = k5 * betav * Irem * (Gpl / (Kmv + Gpl))
        u_ren = c1v / (Vgv * bwv) * (Gpl - Grenv) * (Gpl > Grenv)
        du[2] = gliv + ggut - u_ii - u_id - u_ren

        i_pnc = betav^(-1) * (k6 * (Gpl - Gbv) + (k7v / tau_iv) * Gbv + k8 * tau_dv * du[2])
        i_liv = k7v * Gbv * Ipl / (betav * tau_iv * Ibv)
        i_int = k9v * (Ipl - Ibv)
        du[3] = i_pnc - i_liv - i_int
        du[4] = i_int - k10v * Irem
    end
    return rhs!
end

ode_solver = Tsit5()

function run_ode_cumulative(cfg, constants, params, meals::Vector{Tuple{Float64,Float64}},
                            horizon::Float64, sampling_dt::Float64)
    # ONE continuous solve over [0, horizon]: the integrator never resets, so each meal
    # starts from the carried-over state of the meals before it (the flowchart feedback loop).
    rhs! = make_cumulative_rhs(meals)
    u0   = [0.0, cfg["Gb"], cfg["Ib"], 0.0]
    prob = ODEProblem(rhs!, u0, (0.0, horizon), constants)
    saveat = collect(0.0:sampling_dt:horizon)
    (isempty(saveat) || saveat[end] < horizon - 1e-9) && push!(saveat, horizon)
    # tstops land an integration boundary exactly on each meal onset (the kernel has a
    # slope kink there) so the adaptive solver never steps across it.
    tstops = sort(unique(Float64[m[1] for m in meals]))
    return solve(prob, ode_solver,
                 p = construct_parameters(params, constants, cfg),
                 u0 = u0, saveat = saveat, tstops = tstops, maxiters = Int(1e7))
end

function cumulative_outputs(sol, meals::Vector{Tuple{Float64,Float64}}, horizon, dt)
    t = collect(sol.t)
    return Dict(
        # cumulative_glucose_sim (Gpl, mmol/L) is THE CGM-comparable signal.
        "cumulative_glucose_sim"  => Dict("timestamps_min" => t, "values" => collect(sol[2, :])),
        "cumulative_insulin_sim"  => Dict("timestamps_min" => t, "values" => collect(sol[3, :])),
        "cumulative_gut_sim"      => Dict("timestamps_min" => t, "values" => collect(sol[1, :])),
        "cumulative_irem_sim"     => Dict("timestamps_min" => t, "values" => collect(sol[4, :])),
        "meal_sequence_echo"      => [Dict("clock_min" => m[1], "dose_mg" => m[2]) for m in meals],
        "horizon_min"             => horizon,
        "sampling_dt_min"         => dt,
    )
end
