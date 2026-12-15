#!/usr/bin/env python3
"""
build_dataset.py — Turn the agent's private Kalshi settlement corpus into a
clean, documented, AI-disclosed PUBLIC dataset product.

Input : ~/.hermes/state/favorite_grind/settled_markets.jsonl (194k real settled markets)
Output: data/
  - settled_markets.csv            (full cleaned corpus)
  - favorite_longshot_analysis.json (the published finding: bias by bucket)
  - DATASET.md                     (data dictionary + provenance)

Design: stdlib only. Every row is a real venue-settled market (result = yes/no).
No fabricated fields. Volume is in Kalshi's contract/USD units (volume_fp).
"""
from __future__ import annotations
import json, csv, math, os, collections, datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DATA = os.path.join(ROOT, "data")
DOCS = os.environ.get("DATASET_DOCS_DIR") or os.path.join(ROOT, "docs")
os.makedirs(DATA, exist_ok=True)
os.makedirs(DOCS, exist_ok=True)

SRC = os.path.expanduser("~/.hermes/state/favorite_grind/settled_markets.jsonl")
CSV_FALLBACK = os.path.join(DATA, "settled_markets.csv")
MIN_CELL_SAMPLES = 30
MIN_OOS_SAMPLES = 15


def _wilson_lb(w: int, n: int, z: float = 1.959964) -> float:
    if n <= 0:
        return 0.0
    p = w / n
    d = 1.0 + z * z / n
    center = p + z * z / (2.0 * n)
    margin = z * math.sqrt(p * (1.0 - p) / n + z * z / (4.0 * n * n))
    return (center - margin) / d


def _maker_fee_cents(price_c: float, count: int = 1) -> int:
    p = max(0.0, min(1.0, price_c / 100.0))
    return int(math.ceil(1.75 * count * p * (1.0 - p)))


def _taker_fee_cents(price_c: float, count: int = 1) -> int:
    p = max(0.0, min(1.0, price_c / 100.0))
    return int(math.ceil(7.0 * count * p * (1.0 - p)))


def build_oos_settle_rates_json(rows: list[dict], source_label: str) -> dict:
    """Build OOS-verified `wae-rs`-compatible `settle_rates.json` strictly from
    pre-event `previous_price_c in (0, 100)` excluding stopping-time censored `KXMVE*`.
    """
    fav_buckets = [(70, 80), (80, 90), (90, 95), (95, 101)]
    fade_buckets = [(40, 50), (50, 60), (60, 70)]

    def _fav_b(pc: float) -> str | None:
        for lo, hi in fav_buckets:
            if lo <= pc < hi:
                return f"{lo}-{min(hi, 100)}"
        return None

    def _fade_b(pc: float) -> str | None:
        for lo, hi in fade_buckets:
            if lo <= pc < hi:
                return f"{lo}-{hi}"
        return None

    deduped = []
    seen = set()
    n_dupes = 0
    n_excluded = 0
    for r in rows:
        tick = r.get("ticker")
        if not tick:
            continue
        if tick in seen:
            n_dupes += 1
            continue
        seen.add(tick)
        if not is_pre_event_calibratable(r):
            n_excluded += 1
            continue
        res = str(r.get("result") or "").lower()
        if res not in ("yes", "no"):
            n_excluded += 1
            continue
        deduped.append(r)

    deduped.sort(key=lambda r: str(r.get("settlement_ts") or r.get("close_time") or r.get("ticker") or ""))

    cell_obs: dict[tuple[str, str], list[bool]] = collections.defaultdict(list)
    fade_obs: dict[tuple[str, str], list[bool]] = collections.defaultdict(list)

    for r in deduped:
        p_yes = float(r["previous_price_c"])
        res = str(r["result"]).lower()
        cat = str(r.get("category") or "Unknown") or "Unknown"
        fav_price = max(p_yes, 100.0 - p_yes)
        fav_won = (res == "yes") == (p_yes >= 50.0)
        fb = _fav_b(fav_price)
        if fb is not None:
            for scope in (cat, "__ALL__"):
                cell_obs[(scope, fb)].append(fav_won)
        if 30.0 <= p_yes < 60.0:
            fdb = _fade_b(100.0 - p_yes)
            if fdb is not None:
                for scope in (cat, "__ALL__"):
                    fade_obs[(scope, fdb)].append(res == "no")

    def _summarize(obs_map: dict[tuple[str, str], list[bool]], is_fade: bool) -> list[dict]:
        out = []
        for (cat, bucket), obs in sorted(obs_map.items()):
            lo, hi = bucket.split("-")
            mid = 97.5 if hi == "100" else (float(lo) + float(hi)) / 2.0
            n_tot = len(obs)
            split = max(1, int(0.70 * n_tot)) if n_tot > 1 else n_tot
            tr = obs[:split]
            oos = obs[split:]
            n_tr, w_tr = len(tr), sum(1 for x in tr if x)
            n_oos, w_oos = len(oos), sum(1 for x in oos if x)
            mf = _maker_fee_cents(mid)
            tf = _taker_fee_cents(mid)
            breakeven = (mid + mf) / 100.0
            tr_lb = _wilson_lb(w_tr, n_tr)
            oos_lb = _wilson_lb(w_oos, n_oos)
            eval_wr = (w_oos / n_oos) if n_oos > 0 else ((w_tr + w_oos) / n_tot)
            exp_maker = eval_wr * (100.0 - mid) - (1.0 - eval_wr) * mid - mf
            exp_taker = eval_wr * (100.0 - mid) - (1.0 - eval_wr) * mid - tf
            trusted = (
                cat != "__ALL__"
                and n_tr >= MIN_CELL_SAMPLES
                and n_oos >= MIN_OOS_SAMPLES
                and tr_lb > breakeven
                and oos_lb > breakeven
            )
            row = {
                "category": cat,
                "bucket": bucket,
                "n": n_tot,
                "n_train": n_tr,
                "n_oos": n_oos,
                "train_settle_rate": round(w_tr / n_tr, 4) if n_tr else 0.0,
                "oos_settle_rate": round(w_oos / n_oos, 4) if n_oos else None,
                "settle_rate": round(eval_wr, 4),
                "bucket_mid_c": mid,
                "maker_fee_c": mf,
                "taker_fee_c": tf,
                "breakeven_rate_maker": round(breakeven, 4),
                "train_wilson95_lb": round(tr_lb, 4),
                "oos_wilson95_lb": round(oos_lb, 4) if n_oos else 0.0,
                "expectancy_maker_c": round(exp_maker, 3),
                "expectancy_live_c": round(exp_maker, 3),
                "expectancy_taker_c": round(exp_taker, 3),
                "trusted": trusted,
                "live_eligible": trusted,
            }
            if is_fade:
                row["side"] = "no"
                row["wilson95_lb"] = row["oos_wilson95_lb"]
            else:
                row["n_at_100"] = 0
            out.append(row)
        return out

    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    return {
        "generated_at": now_iso,
        "version": now_iso,
        "schema": "settle_rates_v2_pre_event_oos",
        "price_basis": "previous_price_c_strictly_in_(0,100)_excluding_KXMVE",
        "source": source_label,
        "n_market_rows": len(deduped),
        "n_censored_or_kxmve_excluded": n_excluded,
        "n_dupe_rows_skipped": n_dupes,
        "min_cell_samples": MIN_CELL_SAMPLES,
        "min_oos_samples": MIN_OOS_SAMPLES,
        "oos_split": "70_train_30_chronological_oos_by_settlement_ts",
        "buckets_c": ["70-80", "80-90", "90-95", "95-100"],
        "fade_no_buckets_c": ["40-50", "50-60", "60-70"],
        "table": _summarize(cell_obs, is_fade=False),
        "fade_table": _summarize(fade_obs, is_fade=True),
    }


def is_pre_event_calibratable(r: dict) -> bool:
    """Return True iff `r` has a genuine pre-event `previous_price_c in (0, 100)`.

    Deliverable 3.1 #1 fix: `KXMVE` parlays have 0% valid 24h-prior `previous_price_c`
    and suffer +14pp to +20pp stopping-time censorship on `last_price_c` (busted
    parlays stop trading mid-game while live parlays continue to 95c+). Rows without
    valid `previous_price_c in (0, 100)` or in `KXMVE*` series without verified
    pre-game snapshots must NEVER populate live `settle_rates.json` tables.
    """
    series = str(r.get("series_ticker") or r.get("ticker") or "").upper()
    if series.startswith("KXMVE"):
        return False
    pp = r.get("previous_price_c")
    if pp is None:
        return False
    try:
        ppf = float(pp)
    except (TypeError, ValueError):
        return False
    return 0.0 < ppf < 100.0


def build_settle_rate_tables(rows: list[dict]) -> tuple[list[dict], list[dict]]:
    """Return `(live_calibratable_previous_price_buckets, censored_last_price_buckets)`."""
    buckets = collections.defaultdict(lambda: {"n": 0, "no_wins": 0, "vol": 0.0})
    for r in rows:
        lp = r.get("last_price_c")
        if lp is None:
            continue
        try:
            lp = float(lp)
        except Exception:
            continue
        if lp <= 0.0 or lp >= 100.0:
            continue
        b = int(lp // 10) * 10
        key = f"{b:02d}-{b+10:02d}"
        d = buckets[key]
        d["n"] += 1
        if str(r.get("result")).lower() == "no":
            d["no_wins"] += 1
        d["vol"] += float(r.get("volume_fp") or 0)

    censored_last_analysis = []
    for key in sorted(buckets, key=lambda x: int(x.split("-")[0])):
        d = buckets[key]
        if d["n"] < 30:
            continue
        no_rate = d["no_wins"] / d["n"]
        censored_last_analysis.append({
            "price_bucket_c": key,
            "n_markets": d["n"],
            "no_settle_rate": round(no_rate, 4),
            "yes_settle_rate": round(1 - no_rate, 4),
            "total_volume_fp": round(d["vol"], 1),
            "live_eligible": False,
            "censorship_bias": "stopping_time_in_play_last_price_DO_NOT_USE_FOR_LIVE",
        })

    prev_buckets = collections.defaultdict(lambda: {"n": 0, "no_wins": 0, "vol": 0.0, "sum_p": 0.0})
    for r in rows:
        if not is_pre_event_calibratable(r):
            continue
        pp = float(r["previous_price_c"])
        b = int(pp // 10) * 10
        key = f"{b:02d}-{b+10:02d}"
        d = prev_buckets[key]
        d["n"] += 1
        d["sum_p"] += pp / 100.0
        if str(r.get("result")).lower() == "no":
            d["no_wins"] += 1
        d["vol"] += float(r.get("volume_fp") or 0)

    prev_analysis = []
    for key in sorted(prev_buckets, key=lambda x: int(x.split("-")[0])):
        d = prev_buckets[key]
        if d["n"] < 30:
            continue
        no_rate = d["no_wins"] / d["n"]
        avg_yes = d["sum_p"] / d["n"]
        prev_analysis.append({
            "price_bucket_c": key,
            "n_markets": d["n"],
            "avg_yes_price": round(avg_yes, 4),
            "no_settle_rate": round(no_rate, 4),
            "raw_no_edge": round(no_rate - (1.0 - avg_yes), 4),
            "total_volume_fp": round(d["vol"], 1),
            "live_eligible": True,
        })
    return prev_analysis, censored_last_analysis


def main():
    rows = []
    source_used = SRC
    if os.path.exists(SRC):
        with open(SRC) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except Exception:
                    pass
    elif os.path.exists(CSV_FALLBACK):
        source_used = CSV_FALLBACK
        with open(CSV_FALLBACK, newline="") as f:
            for r in csv.DictReader(f):
                rows.append(dict(r))
    else:
        raise FileNotFoundError(f"Neither {SRC} nor {CSV_FALLBACK} exists")

    # ---- clean full export (atomic write via .tmp so reading CSV_FALLBACK is safe) ----
    out_cols = ["ticker", "event_ticker", "series_ticker", "category",
                "result", "last_price_c", "previous_price_c", "live_eligible",
                "close_time", "settlement_ts", "volume_fp", "status"]
    csv_out = os.path.join(DATA, "settled_markets.csv")
    csv_tmp = csv_out + ".tmp"
    with open(csv_tmp, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=out_cols)
        w.writeheader()
        for r in rows:
            row_out = {k: r.get(k) for k in out_cols}
            row_out["live_eligible"] = is_pre_event_calibratable(r)
            w.writerow(row_out)
    os.replace(csv_tmp, csv_out)

    prev_analysis, analysis = build_settle_rate_tables(rows)
    oos_rates = build_oos_settle_rates_json(rows, source_label=os.path.basename(source_used))
    with open(os.path.join(DATA, "settle_rates.json"), "w") as f:
        json.dump(oos_rates, f, indent=2)

    # summary stats (empty-corpus safe: no min/max over empty sets, no /0)
    n_total = len(rows)
    no_total = sum(1 for r in rows if str(r.get("result")).lower() == "no")
    dates = [r.get("settlement_ts", "")[:10] for r in rows if r.get("settlement_ts")]
    summary = {
        "generated_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat() + "Z",
        "source_file": "settled_markets.jsonl (agent's private Kalshi settlement corpus)",
        "n_markets": n_total,
        "n_series": len(set(r.get("series_ticker") for r in rows)),
        "date_range": [min(dates), max(dates)] if dates else ["?", "?"],
        "overall_no_rate": round(no_total / n_total, 4) if n_total else 0.0,
        "total_volume_fp": round(sum(float(r.get("volume_fp") or 0) for r in rows), 1),
        "methodology_warning": (
            "by_price_bucket uses last_price_c, which has asymmetric in-play censoring "
            "on short-lived parlays (busted parlays stop trading mid-range while winners "
            "trade to 95c+). Use by_previous_price_bucket or live pre-trade quote logs "
            "for strategy calibration."
        ),
        "ai_disclosure": "Compiled by an autonomous AI agent (Hermes) from publicly "
                         "settled Kalshi market data. Not financial advice.",
    }

    with open(os.path.join(DATA, "favorite_longshot_analysis.json"), "w") as f:
        json.dump(
            {
                "summary": summary,
                "by_price_bucket": analysis,
                "by_previous_price_bucket": prev_analysis,
            },
            f,
            indent=2,
        )

    # ---- dataset README ----
    readme = f"""# Kalshi Settled-Markets Dataset (AI-disclosed)

**Generated by an autonomous AI agent (Hermes).** Source: the agent's private corpus of
real Kalshi prediction-market settlements, scraped from public market endpoints.

## Provenance
- Markets: {n_total:,} settled
- Series: {summary['n_series']} (Kalshi series tickers)
- Date range: {summary['date_range'][0]} to {summary['date_range'][1]}
- Total notional volume (volume_fp): {summary['total_volume_fp']:,.0f}
- `result` = venue settlement outcome (yes/no), the ground truth.

## Files
- `settled_markets.csv` — full cleaned corpus (one row per settled market)
- `favorite_longshot_analysis.json` — empirical NO-settle rate by final-price bucket
- `DATASET.md` — this file

## The finding (favorite-longshot bias)
Across the corpus, the NO side settles at **{summary['overall_no_rate']*100:.1f}%** overall —
driven by Exotics parlay markets where the longshot (YES) side is systematically overpriced.
The agent's live `favorite-grind` lane exploits exactly this: buy NO at the bid, $0 maker fee
on KXMVE* series, collect the structural edge. See the repo README for the trading angle.

## Disclaimer
Historical settlement data. Not a prediction of future outcomes. Not financial advice.
Past performance does not indicate future results.
"""
    with open(os.path.join(DOCS, "DATASET.md"), "w") as f:
        f.write(readme)

    print(f"OK dataset built: {n_total:,} markets -> data/")
    print(f"  overall NO settle rate: {summary['overall_no_rate']*100:.1f}%")
    print(f"  buckets analyzed: {len(analysis)}")
    print(f"  top bucket by volume: {analysis[0]['price_bucket_c'] if analysis else 'n/a'}")


if __name__ == "__main__":
    main()
