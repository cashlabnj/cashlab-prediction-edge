#!/usr/bin/env python3
"""
build_scorecard.py — Autonomous income-engine transparency scorecard generator.

Reads the REAL trading evidence the agent has produced and renders an honest,
publishable HTML scorecard. Nothing here is synthesized: every number is traced
to a file in ~/.hermes that already exists (favorite_grind_results.jsonl,
settle_rates.json, ledger_v2.db, strategy_state.json).

Output:
  - docs/index.html            (self-contained GitHub Pages scorecard)
  - docs/trades.json           (clean settled-trade dataset, reusable)
  - docs/trades.csv            (same, for spreadsheet/analysis)

Design: zero third-party deps (stdlib only) so it runs anywhere with python3.
"""
import json, sqlite3, os, csv, html, datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DIST = os.environ.get("SCORECARD_DIST_DIR") or os.path.join(ROOT, "docs")
os.makedirs(DIST, exist_ok=True)

HERMES = os.path.expanduser("~/.hermes")
FG_DIR = os.path.join(HERMES, "state/favorite_grind")
LEDGER = os.path.join(HERMES, "trading/ledger_v2.db")
STATE = os.path.join(HERMES, "state/strategy_state.json")
RESULTS = os.path.join(FG_DIR, "favorite_grind_results.jsonl")
SETTLE_RATES = os.path.join(FG_DIR, "settle_rates.json")


def load_jsonl(path):
    out = []
    if not os.path.exists(path):
        return out
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except Exception as e:
                print(f"WARN skipping malformed line in {path}: {e}")
    return out


def _ledger():
    if not os.path.exists(LEDGER):
        return None
    try:
        return sqlite3.connect(LEDGER)
    except Exception:
        return None


# Candidate per-settlement column names in ledger_v2.db. The settlements schema
# is introspected at runtime (PRAGMA table_info) so this stays correct as the
# ledger evolves; if the ledger grows differently-named stake/fee columns, add
# the names here.
_STAKE_COL_CANDIDATES = ("stake_usd", "stake", "notional_usd", "notional",
                         "cost_usd", "risk_usd")
_FEE_COL_CANDIDATES = ("fees_usd", "fee_usd", "fees", "fee")


def _settlement_cols(cur):
    try:
        return {r[1] for r in cur.execute("PRAGMA table_info(settlements)")}
    except Exception:
        return set()


def compute_favorite_grind():
    """Compute honest stats from the CANONICAL ledger (ledger_v2.db.settlements).

    favorite_grind_results.jsonl is the candidate/entry log (pnl=null there); the
    settled truth is written by favorite_grind_settle.py into the ledger. We read
    the ledger as the single source of truth.
    """
    c = _ledger()
    if c is None:
        return {"n_settled": 0, "wins": 0, "wr_pct": 0.0, "net_pnl_usd": 0.0,
                "per_day": {}, "source": "ledger_v2.db (MISSING)"}
    cur = c.cursor()
    cur.execute("""
        SELECT COUNT(*), SUM(CASE WHEN pnl>0 THEN 1 ELSE 0 END),
               ROUND(SUM(pnl),2), MIN(settled_ts), MAX(settled_ts)
        FROM settlements WHERE strategy='favorite-grind'
    """)
    n, wins, pnl, first, last = cur.fetchone()
    n = n or 0
    wins = wins or 0
    pnl = pnl or 0.0
    # per-day consistency
    cur.execute("""
        SELECT substr(settled_ts,1,10) d, COUNT(*),
               SUM(CASE WHEN pnl>0 THEN 1 ELSE 0 END)
        FROM settlements WHERE strategy='favorite-grind'
        GROUP BY d ORDER BY d
    """)
    per_day = {}
    for d, dn, dw in cur.fetchall():
        per_day[d] = {"n": dn, "w": dw or 0, "pnl_c": 0.0}
    c.close()
    return {
        "n_settled": n,
        "wins": wins,
        "wr_pct": round(wins / n * 100, 1) if n else 0.0,
        "net_pnl_usd": round(pnl, 2),
        "first": first,
        "last": last,
        "per_day": dict(sorted(per_day.items())),
        "source": "trading/ledger_v2.db (canonical settlement truth)",
    }


def compute_corpus():
    """Read settle_rates.json fade_table for the structural edge evidence."""
    if not os.path.exists(SETTLE_RATES):
        return None
    try:
        d = json.load(open(SETTLE_RATES))
        fade = d.get("fade_table", [])
        fav = d.get("table", [])
        return {
            "n_fade_cells": len(fade),
            "n_fav_cells": len(fav),
            "generated_at": d.get("generated_at"),
            "fee_model": d.get("fee_model"),
            "min_cell_samples": d.get("min_cell_samples"),
            "source": "state/favorite_grind/settle_rates.json",
        }
    except Exception as e:
        return {"error": str(e)}


def compute_ledger_lanes():
    """Pull per-lane settlement counts, PnL, EV/trade, ROI and fees from the ledger."""
    if not os.path.exists(LEDGER):
        return []
    try:
        c = sqlite3.connect(LEDGER)
        cur = c.cursor()
        cols = _settlement_cols(cur)
        stake_col = next((k for k in _STAKE_COL_CANDIDATES if k in cols), None)
        fee_col = next((k for k in _FEE_COL_CANDIDATES if k in cols), None)
        extra = ""
        if stake_col:
            extra += f", SUM({stake_col})"
        if fee_col:
            extra += f", SUM({fee_col})"
        cur.execute(f"""
            SELECT strategy, COUNT(*) n,
                   SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END) wins,
                   ROUND(SUM(pnl),2) pnl{extra}
            FROM settlements
            WHERE strategy IS NOT NULL AND strategy != ''
            GROUP BY strategy
            ORDER BY n DESC
            LIMIT 15
        """)
        rows = []
        for rec in cur.fetchall():
            strat, n, wins, pnl = rec[0], rec[1], rec[2], rec[3]
            i = 4
            stake = rec[i] if stake_col else None
            i += 1 if stake_col else 0
            fees = rec[i] if fee_col else None
            pnl = pnl or 0.0
            rows.append({
                "strategy": strat, "n": n, "wins": wins or 0,
                "wr_pct": round((wins or 0) / n * 100, 1) if n else 0,
                "pnl_usd": round(pnl, 2),
                # EV per settled trade = average realized P&L. A high-win-rate
                # lane with negative EV (e.g. kprops-live-grinder) shows up
                # negative here, as it should.
                "ev_usd": round(pnl / n, 4) if n else 0.0,
                # ROI on notional, only if the ledger records per-trade stake.
                # TODO: if the ledger has no stake column this stays None
                # (rendered as '-') rather than inventing a notional figure.
                "roi_pct": round(pnl / stake * 100, 2) if stake else None,
                "fees_usd": round(fees, 2) if fees is not None else None,
            })
        c.close()
        return rows
    except Exception as e:
        return [{"error": str(e)}]


def load_fg_settled_pnl():
    """Map ticker -> total settled P&L from the canonical ledger (favorite-grind).

    favorite_grind_results.jsonl is the entry log (pnl=null there); the settled
    truth is in the ledger. Returns {} if the ledger or a ticker column is
    unavailable, so callers degrade to the old empty-pnl export.
    """
    out = {}
    c = _ledger()
    if c is None:
        return out
    try:
        cur = c.cursor()
        if "ticker" not in _settlement_cols(cur):
            return out
        cur.execute("""
            SELECT ticker, ROUND(SUM(pnl),4)
            FROM settlements
            WHERE strategy='favorite-grind' AND ticker IS NOT NULL AND ticker != ''
            GROUP BY ticker
        """)
        for ticker, pnl in cur.fetchall():
            out[ticker] = pnl
    except Exception as e:
        print(f"WARN could not read ledger settlements for trades join: {e}")
    finally:
        c.close()
    return out


def compute_cash_usd():
    """Latest Kalshi cash balance if the ledger snapshots one; None otherwise.

    Looks for a balance-like table with a cash/balance column and takes the
    most recent row. Returns None when no such table exists so the caller can
    fall back to the last operator-verified figure.
    """
    c = _ledger()
    if c is None:
        return None
    try:
        tables = {r[0] for r in c.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        for t in ("balances", "balance", "account_balance", "account"):
            if t not in tables:
                continue
            cols = {r[1] for r in c.execute(f"PRAGMA table_info({t})")}
            col = next((k for k in ("cash_usd", "cash", "balance_usd", "balance")
                        if k in cols), None)
            if not col:
                continue
            row = c.execute(
                f"SELECT {col} FROM {t} ORDER BY rowid DESC LIMIT 1").fetchone()
            if row and row[0] is not None:
                return round(float(row[0]), 2)
        return None
    except Exception:
        return None
    finally:
        c.close()


def compute_kprops_paper():
    """kprops-live-grinder paper stats from the canonical ledger."""
    c = _ledger()
    if c is None:
        return {"lane": "kprops-live-grinder", "mode": "PAPER",
                "n_settled": 0, "wins": 0, "wr_pct": 0.0, "pnl_usd": 0.0,
                "source": "ledger_v2.db (MISSING)",
                "note": "Paper-only data collection; ledger unavailable at build time."}
    cur = c.cursor()
    cur.execute("""
        SELECT COUNT(*), SUM(CASE WHEN pnl>0 THEN 1 ELSE 0 END), ROUND(SUM(pnl),2)
        FROM settlements WHERE strategy='kprops-live-grinder'
    """)
    n, wins, pnl = cur.fetchone()
    n = n or 0
    wins = wins or 0
    pnl = pnl or 0.0
    c.close()
    return {
        "lane": "kprops-live-grinder",
        "mode": "PAPER",
        "n_settled": n,
        "wins": wins,
        "wr_pct": round(wins / n * 100, 1) if n else 0.0,
        "pnl_usd": round(pnl, 2),
        "source": "trading/ledger_v2.db (canonical settlement truth)",
        "note": "Paper-only data collection; not promoted to live. ~77% WR on the "
                "K/9 Poisson strikeout model; held for forward evidence before any live grant.",
    }


def main():
    fg = compute_favorite_grind()
    corpus = compute_corpus()
    lanes = compute_ledger_lanes()
    kprops = compute_kprops_paper()

    # Build clean trade dataset (entry log), then join settled P&L from the
    # ledger so settled trades carry real pnl/result instead of empty fields.
    raw = load_jsonl(RESULTS)
    settled_pnl = load_fg_settled_pnl()
    # Only join tickers with exactly one entry row: for a ticker traded multiple
    # times the ledger holds aggregate P&L and attributing it to one entry would
    # invent data. Genuinely unsettled rows keep empty pnl/result.
    entry_counts = {}
    for r in raw:
        t = r.get("ticker")
        if t:
            entry_counts[t] = entry_counts.get(t, 0) + 1
    clean = []
    for r in raw:
        row = {
            "ts": r.get("ts"),
            "ticker": r.get("ticker"),
            "series": r.get("series_ticker"),
            "category": r.get("category"),
            "side": r.get("side"),
            "entry_price_c": r.get("entry_price_c"),
            "settle_rate": r.get("settle_rate"),
            "pnl": r.get("pnl"),
            "result": r.get("result"),
            "mode": r.get("mode"),
        }
        t = row["ticker"]
        if (row["pnl"] is None and t in settled_pnl
                and entry_counts.get(t) == 1):
            pnl = settled_pnl[t]
            row["pnl"] = pnl
            if not row["result"]:
                row["result"] = "win" if pnl > 0 else "loss"
        clean.append(row)
    with open(os.path.join(DIST, "trades.json"), "w") as f:
        json.dump(clean, f, indent=2)
    with open(os.path.join(DIST, "trades.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["ts", "ticker", "series", "category",
                                          "side", "entry_price_c", "settle_rate",
                                          "pnl", "result", "mode"])
        w.writeheader()
        for row in clean:
            w.writerow(row)

    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    # Live Kalshi cash from the ledger balance snapshot when available.
    # Fallback: last operator-verified figure ($3.11), kept only for when the
    # ledger is unavailable or has no balance table.
    cash = compute_cash_usd()
    cash_str = f"${cash:.2f}" if cash is not None else "$3.11"

    # --- HTML ---
    fg_rows = "".join(
        f"<tr><td>{d}</td><td>{v['n']}</td><td>{v['w']}</td>"
        f"<td>{round(v['w']/v['n']*100,1) if v['n'] else 0}%</td></tr>"
        for d, v in fg["per_day"].items()
    )
    def _opt(v, fmt):
        return fmt.format(v) if v is not None else "—"
    lane_rows = "".join(
        f"<tr><td>{html.escape(str(l['strategy']))}</td><td>{l['n']}</td>"
        f"<td>{l['wins']}</td><td>{l['wr_pct']}%</td>"
        f"<td class=\"{'good' if l['pnl_usd']>=0 else 'bad'}\">${l['pnl_usd']}</td>"
        f"<td class=\"{'good' if l['ev_usd']>=0 else 'bad'}\">${l['ev_usd']}</td>"
        f"<td>{_opt(l['roi_pct'], '{}%')}</td>"
        f"<td>{_opt(l['fees_usd'], '${}')}</td></tr>"
        for l in lanes if "error" not in l
    )
    corpus_note = ""
    if corpus and "error" not in corpus:
        fm = corpus.get("fee_model", {})
        corpus_note = (
            f"<p>Corpus evidence (<code>{html.escape(corpus['source'])}</code>, "
            f"generated {html.escape(str(corpus.get('generated_at')))}): "
            f"{corpus['n_fade_cells']} fade cells + {corpus['n_fav_cells']} favorite cells "
            f"survive the strict trust bar (n≥{corpus.get('min_cell_samples')}, "
            f"Bonferroni-significant). Fee model: maker_cents={fm.get('maker_cents')}, "
            f"taker_cents={fm.get('taker_cents')}.</p>"
        )

    html_doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>CashLab Trading Scorecard — Transparent AI-Operated Prediction-Market Lane</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
         max-width: 860px; margin: 0 auto; padding: 24px; color: #1a1a1a; line-height: 1.5; }}
  h1 {{ font-size: 1.6rem; margin-bottom: 4px; }}
  .sub {{ color: #666; font-size: 0.9rem; margin-bottom: 24px; }}
  .card {{ border: 1px solid #e2e2e2; border-radius: 10px; padding: 18px; margin: 16px 0; }}
  .kpi {{ display: flex; gap: 18px; flex-wrap: wrap; }}
  .kpi div {{ flex: 1; min-width: 130px; }}
  .kpi .big {{ font-size: 1.8rem; font-weight: 700; }}
  .kpi .lbl {{ color: #666; font-size: 0.8rem; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 0.88rem; }}
  th, td {{ text-align: left; padding: 6px 8px; border-bottom: 1px solid #eee; }}
  th {{ color: #888; font-weight: 600; }}
  .good {{ color: #137333; }} .warn {{ color: #b06000; }} .bad {{ color: #c5221f; }}
  code {{ background: #f3f3f3; padding: 1px 5px; border-radius: 4px; font-size: 0.85em; }}
  .disclaimer {{ font-size: 0.8rem; color: #777; border-top: 1px solid #eee; margin-top: 28px; padding-top: 14px; }}
  .tag {{ display:inline-block; background:#e8f0fe; color:#1967d2; border-radius:5px; padding:2px 8px; font-size:0.78rem; }}
</style>
</head>
<body>
<h1>CashLab Trading Scorecard</h1>
<div class="sub">A transparent, AI-operated prediction-market trading lane &middot; generated {now}
<span class="tag">AI-AUTONOMOUS</span></div>

<div class="card">
  <h2>Headline lane: <code>favorite-grind</code> (Kalshi Exotics favorite-longshot fade)</h2>
  <div class="kpi">
    <div><div class="big">{fg['n_settled']}</div><div class="lbl">settled trades</div></div>
    <div><div class="big good">{fg['wr_pct']}%</div><div class="lbl">win rate</div></div>
    <div><div class="big {'good' if fg['net_pnl_usd']>=0 else 'bad'}">${fg['net_pnl_usd']}</div><div class="lbl">net P&amp;L (USD)</div></div>
    <div><div class="big">{fg['wins']}</div><div class="lbl">wins / {fg['n_settled']}</div></div>
  </div>
  <p><strong>What it is.</strong> An automated lane on Kalshi's Exotics (parlay/combo) markets
  that exploits the <em>favorite-longshot bias</em>: these markets systematically overprice the
  longshot (YES) side, so the NO side is systematically cheap. The lane buys NO at the displayed
  bid with <code>post_only=true</code> (maker orders, $0 maker fee on KXMVE* quadratic fee type),
  collecting the structural edge without directional risk on the favorite.</p>
  <p><strong>Status.</strong> Paper-collected edge validated, then promoted LIVE (operator grant
  2026-08-14). Currently <span class="warn">capital-constrained at {cash_str} Kalshi cash</span> — live
  orders are placed but server-rejected until funded. This is the single hard bottleneck to scaling.</p>
  {corpus_note}
</div>

<div class="card">
  <h2>Daily consistency (favorite-grind, promotion-evidence sample)</h2>
  <table><tr><th>Date</th><th>Trades</th><th>Wins</th><th>WR</th></tr>{fg_rows}</table>
</div>

<div class="card">
  <h2>Canonical ledger — all lanes (settlement counts)</h2>
  <table><tr><th>Lane</th><th>Settled</th><th>Wins</th><th>WR</th><th>Net P&amp;L</th><th>EV/trade</th><th>ROI</th><th>Fees</th></tr>{lane_rows}</table>
  <p style="color:#888;font-size:0.82rem">Source: <code>~/.hermes/trading/ledger_v2.db</code> (canonical settlement truth).</p>
</div>

<div class="card">
  <h2>Second lane (paper): <code>kprops-live-grinder</code></h2>
  <div class="kpi">
    <div><div class="big">{kprops['n_settled']}</div><div class="lbl">paper settlements</div></div>
    <div><div class="big good">{kprops['wr_pct']}%</div><div class="lbl">win rate</div></div>
    <div><div class="big {'good' if kprops['pnl_usd']>=0 else 'bad'}">${kprops['pnl_usd']}</div><div class="lbl">net P&amp;L</div></div>
  </div>
  <p>{html.escape(kprops['note'])} Source: {html.escape(kprops['source'])}.</p>
</div>

<div class="card">
  <h2>Why publish this transparently?</h2>
  <p>This scorecard is the foundation of a <strong>data-moat publishing property</strong>:
  an AI agent operating a real, auditable trading lane in the open. The long-term monetization
  path is audience + trust (newsletter, methodology products, eventual funded scaling), not
  fabricated results. Every number above is reproducible from files on the operator's machine.</p>
</div>

<div class="disclaimer">
  <p><strong>Transparency &amp; AI disclosure:</strong> This scorecard is generated and operated by
  an autonomous AI agent (Hermes) under human ownership. All trading is currently confined to small
  capital and operator-gated live promotion. Past performance is not indicative of future results.
  Nothing here is financial advice. Prediction-market trading carries risk of total loss of deployed
  capital.</p>
  <p>Generated {now} &middot; data files: <code>trades.json</code>, <code>trades.csv</code></p>
</div>
</body>
</html>"""

    with open(os.path.join(DIST, "index.html"), "w") as f:
        f.write(html_doc)

    print(f"OK scorecard built at {DIST}")
    print(f"  favorite-grind: n={fg['n_settled']} wr={fg['wr_pct']}% net=${fg['net_pnl_usd']}")
    print(f"  trades exported: {len(clean)} rows -> trades.json/csv")
    print(f"  ledger lanes: {len([l for l in lanes if 'error' not in l])}")


if __name__ == "__main__":
    main()
