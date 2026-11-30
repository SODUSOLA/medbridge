"""Forecast engine (pure functions on a weekly DataFrame; no database).

Index = calendar weeks (Mondays), contiguous. Missing and incomplete weeks are NaN, never zero.
Lag features use calendar offsets, so a gap produces NaN and the row is dropped. Every feature
for origin week t uses only data from weeks <= t (tested)."""
import math
from datetime import timedelta

import numpy as np
import pandas as pd
from sklearn.linear_model import PoissonRegressor
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

HORIZONS = (1, 2, 3, 4)
BACKTEST_WEEKS = 26
MIN_WEATHER_WEEKS = 104
MIN_BASELINE_WEEKS = 52
MIN_ANY_WEEKS = 8
MIN_TRAIN_ROWS = 40
MIN_RECENT_CASES = 5
FACTOR_MIN, FACTOR_MAX = 0.5, 2.0
FEATURES = ["c_t", "c_avg4", "rain_a", "rain_b", "temp_a", "temp_b", "hum_a", "sin", "cos"]


def make_frame(rows: list[dict], last_week) -> pd.DataFrame:
    """rows: dicts with week_start, cases (None if incomplete), rainfall_mm, mean_temp_c,
    mean_humidity. Re-indexed to a contiguous weekly calendar ending at last_week."""
    df = pd.DataFrame(rows)
    if df.empty:
        return pd.DataFrame(columns=["cases", "rain", "temp", "hum"])
    df["week_start"] = pd.to_datetime(df["week_start"])
    df = df.set_index("week_start").sort_index()
    idx = pd.date_range(df.index.min(), pd.Timestamp(last_week), freq="7D")
    df = df.reindex(idx)
    return df.rename(columns={"rainfall_mm": "rain", "mean_temp_c": "temp",
                              "mean_humidity": "hum"})[["cases", "rain", "temp", "hum"]].astype(float)


def origin_features(df: pd.DataFrame) -> pd.DataFrame:
    """Base features per origin week (no target-week terms)."""
    f = pd.DataFrame(index=df.index)
    f["c_t"] = df["cases"]
    f["c_avg4"] = df["cases"].rolling(4).mean()
    f["rain_a"] = df["rain"].rolling(4).sum()
    f["rain_b"] = df["rain"].shift(4).rolling(4).sum()
    f["temp_a"] = df["temp"].rolling(4).mean()
    f["temp_b"] = df["temp"].shift(12).rolling(4).mean()
    f["hum_a"] = df["hum"].rolling(4).mean()
    return f


def horizon_frame(df: pd.DataFrame, h: int) -> pd.DataFrame:
    """Rows indexed by origin week; X features for target week t+h, and y = cases at t+h."""
    f = origin_features(df)
    woy = (f.index + pd.Timedelta(days=7 * h)).isocalendar().week.astype(float).values
    f["sin"] = np.sin(2 * np.pi * woy / 52.0)
    f["cos"] = np.cos(2 * np.pi * woy / 52.0)
    f["y"] = df["cases"].shift(-h)
    return f


def _fit(train: pd.DataFrame):
    m = make_pipeline(StandardScaler(), PoissonRegressor(alpha=0.5, max_iter=2000))
    m.fit(train[FEATURES].values, train["y"].values)  # scaler fitted on training rows only
    return m


def _train_rows(hf: pd.DataFrame, origin_pos: int, h: int) -> pd.DataFrame:
    """Origins whose target week is already known when forecasting from `origin_pos`:
    origin o with o + h <= origin_pos."""
    sub = hf.iloc[: max(0, origin_pos - h + 1)]
    return sub.dropna(subset=FEATURES + ["y"])


def backtest(df: pd.DataFrame) -> dict:
    """Rolling-origin test over the last 26 target weeks, in time order, never shuffled. All
    methods are compared on the same weeks."""
    n = len(df)
    res = {h: [] for h in HORIZONS}
    for h in HORIZONS:
        hf = horizon_frame(df, h)
        for w in range(n - BACKTEST_WEEKS, n):           # target week positions
            o = w - h
            if o < 0 or w - 52 < 0:
                continue
            actual = df["cases"].iloc[w]
            row = hf.iloc[o]
            recent = row["c_avg4"]
            seasonal = df["cases"].iloc[w - 52]
            if any(pd.isna(v) for v in (actual, recent, seasonal)) or row[FEATURES].isna().any():
                continue
            train = _train_rows(hf, o, h)
            if len(train) < MIN_TRAIN_ROWS:
                continue
            pred = float(_fit(train).predict(row[FEATURES].values.reshape(1, -1).astype(float))[0])
            res[h].append({"week": df.index[w].date().isoformat(), "actual": float(actual),
                           "weather_model": pred, "recent_average": float(recent),
                           "seasonal_baseline": float(seasonal)})
    out = {"mae": {}, "n_weeks": {}, "errors": {}}
    for m in ("weather_model", "recent_average", "seasonal_baseline"):
        out["mae"][m] = {}
        out["errors"][m] = {}
        for h in HORIZONS:
            errs = [abs(r[m] - r["actual"]) for r in res[h]]
            out["mae"][m][str(h)] = float(np.mean(errs)) if errs else None
            out["errors"][m][str(h)] = errs
    out["n_weeks"] = {str(h): len(res[h]) for h in HORIZONS}
    return out


def choose_method(bt: dict) -> tuple[str, dict]:
    """Weather model only if it beats BOTH baselines on mean MAE of h=1 and h=2."""
    def avg(m):
        v = [bt["mae"][m][str(h)] for h in (1, 2)]
        return None if any(x is None for x in v) else float(np.mean(v))
    a = {m: avg(m) for m in ("weather_model", "recent_average", "seasonal_baseline")}
    if any(v is None for v in a.values()):
        return "", a
    best_base = min(("recent_average", "seasonal_baseline"), key=lambda m: a[m])
    if a["weather_model"] < a["recent_average"] and a["weather_model"] < a["seasonal_baseline"]:
        return "weather_model", a
    return best_base, a


def _clip(raw):
    f = min(FACTOR_MAX, max(FACTOR_MIN, raw))
    return f, f != raw


def factor_from(raw, recent_cases):
    """Cases -> demand factor. Under 5 recent cases or a bad denominator gives 1."""
    if raw is None or recent_cases is None or recent_cases < MIN_RECENT_CASES \
            or not math.isfinite(raw):
        return 1.0, False
    return _clip(raw)


def pattern_by_week_of_year(df: pd.DataFrame) -> list[dict]:
    s = df["cases"].dropna()
    g = s.groupby(s.index.isocalendar().week.astype(int)).mean()
    return [{"week_of_year": int(k), "avg_cases": round(float(v), 1)} for k, v in g.items()]


def compute_run(df: pd.DataFrame) -> dict:
    """Forecast from the latest complete week (last index with cases). Returns JSON-safe dict."""
    df = df.copy()
    valid = df["cases"].dropna()
    n_complete = int(len(valid))
    base = {"history_weeks": n_complete, "method": "insufficient_data", "limited_history": False,
            "predictions": [], "recent_cases": None, "near_cases": None, "raw_factor": None,
            "demand_factor": 1.0, "factor_capped": False, "weekly_factors": [],
            "highest_week": None, "backtest": None, "pattern": [], "as_of_week": None,
            "note": ""}
    if n_complete < MIN_ANY_WEEKS:
        base["note"] = "Fewer than 8 complete weeks: insufficient data."
        return base
    t_ts = valid.index.max()
    df = df.loc[:t_ts]
    n = len(df)
    t = n - 1
    base["as_of_week"] = t_ts.date().isoformat()
    base["pattern"] = pattern_by_week_of_year(df)
    last4 = df["cases"].iloc[t - 3: t + 1] if t >= 3 else pd.Series([np.nan])
    recent_ok = len(last4) == 4 and not last4.isna().any()
    recent_val = float(last4.mean()) if recent_ok else None
    base["recent_cases"] = recent_val

    def seasonal_at(h):                               # same week last year
        p = t + h - 52
        return None if p < 0 or pd.isna(df["cases"].iloc[p]) else float(df["cases"].iloc[p])

    def seasonal_ratio(hs):                           # last year's target vs last year's t-3..t
        num = [seasonal_at(h) for h in hs]
        den = df["cases"].iloc[t - 3 - 52: t + 1 - 52] if t - 3 - 52 >= 0 else None
        if any(v is None for v in num) or den is None or den.isna().any() or den.mean() == 0:
            return None
        return float(np.mean(num) / den.mean())

    method = None
    bt = None
    if n_complete >= MIN_WEATHER_WEEKS:
        bt = backtest(df)
        m, avgs = choose_method(bt)
        if m:
            method = m
            bt["method_avg_mae_h1_h2"] = avgs
            bt["chosen"] = m
            bt["why"] = ("Weather model beat both baselines on mean MAE of h=1 and h=2."
                         if m == "weather_model" else
                         f"Weather model did not beat both baselines; {m.replace('_', ' ')} chosen.")
            bt["optimistic_note"] = ("The same 26 test weeks also chose the method, so the reported "
                                     "error may be optimistic.")
    if method is None:
        base["limited_history"] = True
        if n_complete >= MIN_BASELINE_WEEKS and all(seasonal_at(h) is not None for h in HORIZONS):
            method = "seasonal_baseline"
        elif recent_ok:
            method = "recent_average"
        elif all(seasonal_at(h) is not None for h in HORIZONS):
            method = "seasonal_baseline"
        else:
            base["note"] = "Required recent values are missing: insufficient data."
            return base
    if method == "weather_model":
        feats_ok = not origin_features(df).iloc[t][[c for c in FEATURES if c not in ("sin", "cos")]].isna().any()
        if not feats_ok or not recent_ok:
            method = "seasonal_baseline" if all(seasonal_at(h) is not None for h in HORIZONS) else \
                ("recent_average" if recent_ok else None)
            if method is None:
                base["note"] = "Required recent values are missing: insufficient data."
                return base
            if bt:
                bt["chosen"] = method
                bt["why"] = "Recent weather or cases were missing; fell back to the next valid method."
    if method == "recent_average" and not recent_ok:
        base["note"] = "Required recent values are missing: insufficient data."
        return base
    preds = {}
    for h in HORIZONS:
        if method == "weather_model":
            hf = horizon_frame(df, h)
            train = _train_rows(hf, t, h)
            x = hf.iloc[t][FEATURES].values.reshape(1, -1).astype(float)
            preds[h] = max(0.0, float(_fit(train).predict(x)[0]))
        elif method == "seasonal_baseline":
            preds[h] = max(0.0, seasonal_at(h))
        else:
            preds[h] = max(0.0, recent_val)
    out_preds = []
    for h in HORIZONS:
        errs = bt["errors"][method][str(h)] if bt else []
        e = float(np.percentile(errs, 80)) if errs else None
        wk = (t_ts + timedelta(days=7 * h)).date().isoformat()
        out_preds.append({"h": h, "week_start": wk, "forecast": round(preds[h], 1),
                          "low": round(max(0.0, preds[h] - e), 1) if e is not None else None,
                          "high": round(preds[h] + e, 1) if e is not None else None,
                          "mae": (bt["mae"][method][str(h)] if bt else None)})
    base["predictions"] = out_preds
    base["method"] = method
    base["highest_week"] = max(out_preds, key=lambda p: p["forecast"])["week_start"]
    near = float(np.mean([preds[1], preds[2]]))
    base["near_cases"] = near

    def weekly_factor(h):
        if method == "weather_model":
            raw = preds[h] / recent_val if recent_val else None
            return factor_from(raw, recent_val)
        if method == "seasonal_baseline":
            return factor_from(seasonal_ratio([h]), recent_val)
        return 1.0, False

    if method == "weather_model":
        raw = near / recent_val if recent_val else None
        f, capped = factor_from(raw, recent_val)
    elif method == "seasonal_baseline":
        raw = seasonal_ratio([1, 2])
        f, capped = factor_from(raw, recent_val)
    else:
        raw, f, capped = None, 1.0, False
    base["raw_factor"] = None if raw is None else round(float(raw), 4)
    base["demand_factor"], base["factor_capped"] = round(float(f), 4), bool(capped)
    base["weekly_factors"] = [{"h": h, "factor": round(float(weekly_factor(h)[0]), 4),
                               "capped": bool(weekly_factor(h)[1])} for h in HORIZONS]
    base["backtest"] = bt
    base["note"] = "Simulated data. Shows how the system works, not how accurate it is."
    return base
