#!/usr/bin/env python3
"""
build_cgmacros_profiles.py — turn the CGMacros dataset into normalized patient profiles
that feed_cgm.py can replay against the HDT platform.

CGMacros (PhysioNet, open CC-BY-NC-SA): 45 participants (15 healthy / 16 pre-diabetes /
14 T2D) with ~10 days of CGM, activity, and meals with KNOWN macronutrients. We:
  • select the first N (default 5) Type-2-diabetic participants (HbA1c > 6.4 %) that have
    clean CGM + meal coverage,
  • build a CGM-panel calibration window from each patient's first post-fast meal
    (breakfast): a real fasting→rise→fall excursion — an OGTT analog the edes-cgm
    estimator can actually fit (a clear glucose rise identifies gut absorption k1,
    so the fit no longer rails k1→0 and the day-replay isn't a flatline). We require a
    fasting gap before the meal and a clear post-meal rise; dose = that meal's carbs
    (naive carbs = glucose 1:1), and
  • emit each patient's first few days of 15-min CGM + meals as a profile JSON.

Calibration goes through the CGM panel (fires edes-cgm), NOT OGTT — CGMacros has no OGTT
curve, and the dataset's strength is dense CGM. No measured-insulin stream (no continuous
insulin in the data); fasting insulin (mcU/mL ≈ mU/L) is attached as an optional scalar.

Units → platform:  Libre GL mg/dL ÷ 18.0 → mmol/L;  carbs g (×Amount Consumed%) identity;
body weight lb ÷ 2.20462 → kg;  fasting insulin mcU/mL → mU/L (1:1).

  python datasets/build_cgmacros_profiles.py                 # → profiles/cgmacros_user-00N.json (×5)
  python datasets/build_cgmacros_profiles.py --n-users 5 --n-days 3 --data datasets/cgmacros
"""
import argparse
import glob
import json
import os
import sys

import pandas as pd

MG_DL_PER_MMOL_L = 18.0
LB_PER_KG = 2.20462
T2D_A1C_PCT = 6.4          # HbA1c % threshold for T2D (range in bio.csv is %, not mmol/mol)
CGM_STEP_MIN = 15          # platform CGM cadence — down-sample the 1-min interpolated series
CALIB_HORIZON_MIN = 180    # length of the calibration challenge window after the meal
# OGTT-like calibration selection: the challenge meal must follow a fasting gap (so glucose
# starts from a fasted baseline, as in an OGTT) and produce a clear rise (so gut absorption
# k1 is identifiable). Picking the largest-carb meal instead can land on a meal stacked on a
# non-fasting state whose CGM dips-then-rises — un-fittable → degenerate k1≈0 → flat prediction.
CALIB_FAST_GAP_MIN = 300   # ≥5 h with no prior meal before the challenge (overnight → breakfast)
CALIB_MIN_RISE_MMOL = 1.5  # the excursion must lift glucose ≥ this above its fasted baseline


def _norm(col: str) -> str:
    return str(col).strip().lower()


def find_col(df: pd.DataFrame, *needles, required=True):
    """Find a column whose normalized name contains all needles (case-insensitive)."""
    for c in df.columns:
        n = _norm(c)
        if all(k in n for k in needles):
            return c
    if required:
        raise KeyError(f"no column matching {needles} in {list(df.columns)}")
    return None


def locate_dataset(root: str):
    """Return (bio_csv_path, {subject_int: cgmacros_csv_path}). Tolerates the zip's
    folder layout (files may sit in root or a nested CGMacros/ dir)."""
    bio = None
    for cand in glob.glob(os.path.join(root, "**", "bio.csv"), recursive=True):
        bio = cand
        break
    files = {}
    for p in glob.glob(os.path.join(root, "**", "CGMacros-*.csv"), recursive=True):
        base = os.path.basename(p)
        digits = "".join(ch for ch in base.replace("CGMacros-", "").split(".")[0] if ch.isdigit())
        if digits:
            files[int(digits)] = p
    if bio is None or not files:
        raise FileNotFoundError(f"could not find bio.csv + CGMacros-*.csv under {root} "
                                f"(bio={bio}, n_files={len(files)}) — is the zip extracted?")
    return bio, files


def select_t2d_subjects(bio_path: str, available: set):
    """Return rows (as dicts) for T2D subjects that also have a CGM file, by subject order."""
    bio = pd.read_csv(bio_path)
    bio.columns = [str(c) for c in bio.columns]
    a1c_col = find_col(bio, "a1c")
    wt_col = find_col(bio, "body", "weight", required=False) or find_col(bio, "weight")
    ins_col = find_col(bio, "insulin", required=False)
    # subject id: explicit column if present, else 1-based row order (row i ↔ CGMacros-00i)
    id_col = (find_col(bio, "subject", required=False) or find_col(bio, "participant", required=False)
              or find_col(bio, "id", required=False))

    rows = []
    for i, (_, r) in enumerate(bio.iterrows(), start=1):
        sid = int(r[id_col]) if id_col and pd.notna(r[id_col]) else i
        try:
            a1c = float(r[a1c_col])
        except (TypeError, ValueError):
            continue
        if a1c <= T2D_A1C_PCT or sid not in available:
            continue
        rows.append({
            "subject": sid,
            "a1c_pct": a1c,
            "body_weight_kg": round(float(r[wt_col]) / LB_PER_KG, 1) if pd.notna(r.get(wt_col)) else None,
            "fasting_insulin_mU_L": (round(float(r[ins_col]), 1)
                                     if ins_col and pd.notna(r.get(ins_col)) else None),
        })
    rows.sort(key=lambda x: x["subject"])
    return rows


def load_patient(csv_path: str):
    """Parse one CGMacros-NNN.csv → (glucose DataFrame[ts, mmolL], meals DataFrame[ts, carbs_g, label])."""
    df = pd.read_csv(csv_path)
    df.columns = [str(c) for c in df.columns]
    ts_col = find_col(df, "timestamp")
    df[ts_col] = pd.to_datetime(df[ts_col], errors="coerce")
    df = df.dropna(subset=[ts_col]).sort_values(ts_col)

    glu_col = find_col(df, "libre", required=False) or find_col(df, "dexcom")
    g = df[[ts_col, glu_col]].dropna()
    g = g.rename(columns={ts_col: "ts", glu_col: "mgdl"})
    g["mmolL"] = (g["mgdl"] / MG_DL_PER_MMOL_L).round(2)

    meal_col = find_col(df, "meal", "type")
    carb_col = find_col(df, "carb")
    amt_col = find_col(df, "amount", "consumed", required=False)
    m = df[df[meal_col].notna() & df[carb_col].notna()].copy()
    frac = (m[amt_col] / 100.0).clip(lower=0, upper=1).fillna(1.0) if amt_col else 1.0
    m["carbs_g"] = (pd.to_numeric(m[carb_col], errors="coerce") * frac).round(1)
    m = m[m["carbs_g"] > 0]
    meals = m[[ts_col, meal_col, "carbs_g"]].rename(columns={ts_col: "ts", meal_col: "label"})
    return g.reset_index(drop=True), meals.reset_index(drop=True)


def downsample_day(day_glu: pd.DataFrame):
    """1-min interpolated CGM → one sample per CGM_STEP_MIN bin (clock_min from midnight)."""
    out = {}
    for _, r in day_glu.iterrows():
        clock = r["ts"].hour * 60 + r["ts"].minute
        bin_min = (clock // CGM_STEP_MIN) * CGM_STEP_MIN
        out.setdefault(bin_min, r["mmolL"])    # first sample in each bin
    return [{"t_min": t, "value_mmolL": float(v)} for t, v in sorted(out.items())]


def _meal_window(glu: pd.DataFrame, start):
    """15-min-binned glucose from `start` to +CALIB_HORIZON_MIN, keyed by minutes-since-start."""
    win = glu[(glu["ts"] >= start) &
              (glu["ts"] <= start + pd.Timedelta(minutes=CALIB_HORIZON_MIN))]
    picked = {}
    for _, r in win.iterrows():
        rel = (r["ts"] - start).total_seconds() / 60.0
        bin_min = int(round(rel / CGM_STEP_MIN) * CGM_STEP_MIN)
        picked.setdefault(bin_min, r["mmolL"])     # first sample in each bin
    return picked


def build_calibration(glu: pd.DataFrame, meals: pd.DataFrame):
    """OGTT-like calibration = the patient's clearest post-fast glucose excursion (an OGTT
    analog), chosen across ALL their meals. Keep meals preceded by a fasting gap
    (≥ CALIB_FAST_GAP_MIN, so glucose starts from a fasted baseline) whose window shows a
    clear rise (≥ CALIB_MIN_RISE_MMOL, peaking after onset), and take the one with the
    largest rise — the most fittable challenge for the edes-cgm estimator, so it can identify
    gut absorption k1 instead of railing it to ~0 (which made the day-replay a flatline).
    Window: glucose from meal start to +CALIB_HORIZON_MIN, 15-min sampled; dose = its carbs.
    None if the patient has no clean challenge anywhere."""
    if meals.empty:
        return None
    ts_all = meals["ts"]
    best = None
    for _, meal in meals.sort_values("ts").iterrows():
        start = meal["ts"]
        prior = ts_all[ts_all < start]
        gap = (start - prior.max()).total_seconds() / 60.0 if not prior.empty else float("inf")
        if gap < CALIB_FAST_GAP_MIN:
            continue                       # stacked on a recent meal → not a fasted challenge
        picked = _meal_window(glu, start)
        ts_min = sorted(picked)
        if len(ts_min) < 6:                # CGM panel needs ≥6 glucose points
            continue
        glucose = [float(picked[t]) for t in ts_min]
        peak = max(glucose)
        rise = peak - glucose[0]           # rise above the fasted baseline
        peak_t = ts_min[glucose.index(peak)]
        if rise < CALIB_MIN_RISE_MMOL or peak_t <= 0:
            continue                       # no clear post-onset rise → un-fittable excursion
        if best is None or rise > best["_rise"]:
            best = {"timestamps_min": ts_min, "glucose": glucose,
                    "dose_g": float(meal["carbs_g"]),
                    "meal_label": str(meal["label"]).strip().lower(),
                    "challenge_date": start.date().isoformat(), "_rise": round(rise, 2)}
    if best is not None:
        best.pop("_rise")
    return best


def build_profile(subject_row, csv_path, user_id, n_days):
    glu, meals = load_patient(csv_path)
    if glu.empty or meals.empty:
        return None
    # Calibration challenge: the patient's clearest post-fast excursion (chosen across all
    # days, independent of which days we stream below).
    calib = build_calibration(glu, meals)
    if not calib:
        return None
    # Stream the first n_days that have enough CGM coverage.
    days = sorted({ts.date() for ts in glu["ts"]})
    day_objs = []
    for d in days:
        dg = glu[glu["ts"].dt.date == d]
        dm = meals[meals["ts"].dt.date == d]
        cgm = downsample_day(dg)
        if len(cgm) < 12:                  # skip sparse days (<3 h of CGM)
            continue
        day_objs.append({
            "date": d.isoformat(),
            "cgm": cgm,
            "meals": [{"clock_min": int(r["ts"].hour * 60 + r["ts"].minute),
                       "carbs_g": float(r["carbs_g"]),
                       "label": str(r["label"]).strip().lower()}
                      for _, r in dm.iterrows()],
        })
        if len(day_objs) >= n_days:
            break
    if not day_objs:
        return None
    return {
        "user_id": user_id,
        "display_name": f"CGMacros-{subject_row['subject']:03d} (T2D, A1c {subject_row['a1c_pct']}%)",
        "source": {"dataset": "CGMacros", "subject": subject_row["subject"],
                   "a1c_pct": subject_row["a1c_pct"],
                   "calibration_meal": calib.get("meal_label"),
                   "calibration_date": calib.get("challenge_date")},
        "body_weight_kg": subject_row["body_weight_kg"] or 80.0,
        "fasting_insulin_mU_L": subject_row["fasting_insulin_mU_L"],
        "calibration": {k: calib[k] for k in ("timestamps_min", "glucose", "dose_g")},
        "ogtt": None,
        "stream_insulin": False,
        "days": day_objs,
    }


def main():
    ap = argparse.ArgumentParser(description="Build HDT patient profiles from CGMacros")
    ap.add_argument("--data", default="datasets/cgmacros", help="CGMacros root (extracted)")
    ap.add_argument("--out", default="profiles", help="output dir for profile JSONs")
    ap.add_argument("--n-users", type=int, default=5)
    ap.add_argument("--n-days", type=int, default=3)
    ap.add_argument("--start-index", type=int, default=2,
                    help="first user-NNN index (default 2 — user-001 is reserved for the synthetic demo)")
    args = ap.parse_args()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

    bio_path, files = locate_dataset(args.data)
    print(f"• dataset: bio={bio_path}  ({len(files)} CGM files)", flush=True)
    candidates = select_t2d_subjects(bio_path, set(files))
    print(f"• {len(candidates)} T2D subjects (A1c > {T2D_A1C_PCT}%) with CGM files", flush=True)

    os.makedirs(args.out, exist_ok=True)
    manifest, built = [], 0
    for row in candidates:
        if built >= args.n_users:
            break
        user_id = f"user-{built + args.start_index:03d}"
        prof = build_profile(row, files[row["subject"]], user_id, args.n_days)
        if not prof:
            print(f"  – subject {row['subject']:03d}: no clean calibration/day, skipping", flush=True)
            continue
        path = os.path.join(args.out, f"cgmacros_{user_id}.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(prof, fh, indent=2)
        built += 1
        n_meals = sum(len(d["meals"]) for d in prof["days"])
        print(f"  ✓ {user_id} ← subject {row['subject']:03d}  "
              f"(A1c {row['a1c_pct']}%, {len(prof['days'])} day(s), {n_meals} meals, "
              f"calib dose {prof['calibration']['dose_g']:.0f} g) → {path}", flush=True)
        manifest.append({"user_id": user_id, **prof["source"], "weight_kg": prof["body_weight_kg"]})

    if built:
        with open(os.path.join(args.out, "cohort_manifest.json"), "w", encoding="utf-8") as fh:
            json.dump(manifest, fh, indent=2)
    print(f"\n• built {built}/{args.n_users} profiles → {args.out}/", flush=True)
    return 0 if built else 1


if __name__ == "__main__":
    sys.exit(main())
