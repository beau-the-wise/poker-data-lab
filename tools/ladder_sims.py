"""Stakes-ladder simulations: 1,000 futures moving up and down the stakes as your bankroll allows.

    python tools\\ladder_sims.py            export inputs, run the R simulations, open the report
    python tools\\ladder_sims.py --no-open

Python writes the inputs from your own data (data\\sims\\):
  mtt_5_60.csv     every $5-60 tournament you've played (cashier), in order: cost and return measured in buy-ins
  cash_params.csv  your online cash spread and win-rate estimate at 2c/5c and below (hand histories)
  cash_history.csv your real running total over those cash hands, drawn before the projections
R (tools\\ladder_sims.R, ggplot2) runs the simulations and writes data\\reports\\sims\\ladder_report.html.
Settings (ladders, move-up/down rules, scenarios) are at the top of the R script.
"""
from __future__ import annotations

import argparse
import glob
import os
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import cashier  # noqa: E402

SIMS = ROOT / "data" / "sims"
REPORT = ROOT / "data" / "reports" / "sims" / "ladder_report.html"
MTT_CATEGORIES = ["Scheduled Tournament", "SitGo Tournament", "OnDemand Tournament", "Cyclones", "Jackpot"]


def export_inputs() -> None:
    SIMS.mkdir(parents=True, exist_ok=True)
    tx = cashier.ledger()
    tx["net"] = tx.money_in - tx.money_out
    tt = tx[tx.category.isin(MTT_CATEGORIES)].copy()
    tt["t_id"] = tt.description.str.extract(r"^(\d+) ")[0]
    tt["label"] = pd.to_numeric(tt.description.str.extract(r"\$([\d.,]+)\s*$")[0].str.replace(",", ""), errors="coerce")
    tt["paid"] = tt.money_out.where(tt.method.isin(["Buy In", "Fee", "Reentry Buy In", "Reentry Fee"]), 0)
    per = tt.groupby("t_id").agg(buyin=("label", "max"), net=("net", "sum"), paid=("paid", "sum"),
                                 when=("occurred_local", "min"))
    per = per[(per.paid > 0) & per.buyin.between(5, 60)].copy()
    per["cost_bi"] = per.paid / per.buyin                    # 1 = one entry, more with re-entries
    per["return_bi"] = (per.net + per.paid) / per.buyin      # winnings + bounties, in buy-ins
    per[["when", "buyin", "cost_bi", "return_bi"]].sort_values("when").to_csv(SIMS / "mtt_5_60.csv")

    ids = {"hand_id": str}
    e = ROOT / "data" / "exports"
    h = pd.read_csv(e / "hands.csv", dtype=ids).merge(pd.read_csv(e / "hand_results.csv", dtype=ids), on="hand_id")
    micro = h[h.stakes.map(lambda s: float(s.split("/")[1]) <= 0.05)].sort_values(["played_at_utc", "hand_id"])
    small = (micro.stakes == "0.01/0.02").astype(float)
    run = pd.DataFrame({"units": np.arange(1, len(micro) + 1), "total": micro.hero_net.cumsum().round(2).values,
                        # share of the last 500 hands played at each stake, for the "which stake" chart
                        "share_1c2c": small.rolling(500, min_periods=1).mean().round(3).values})
    run["share_2c5c"] = 1 - run.share_1c2c
    run[(run.units % 50 == 0) | (run.units == len(run))].to_csv(SIMS / "cash_history.csv", index=False)
    sd = micro.hero_net_bb.std() * 10
    wr = micro.hero_net_bb.mean() * 100
    pd.DataFrame([{"hands": len(micro), "wr_bb100": wr, "sd_bb100": sd,
                   "se_bb100": sd / np.sqrt(len(micro) / 100)}]).to_csv(SIMS / "cash_params.csv", index=False)
    print(f"inputs: {len(per)} tournaments at $5-60 · {len(micro):,} cash hands at 2c/5c and below "
          f"(win rate {wr:+.1f} bb/100, spread {sd:.0f})")


def find_rscript() -> str:
    found = shutil.which("Rscript")
    if found:
        return found
    for pattern in (r"C:\Program Files\R\R-*\bin\Rscript.exe", r"C:\Program Files (x86)\R\R-*\bin\Rscript.exe"):
        hits = sorted(glob.glob(pattern))
        if hits:
            return hits[-1]                                    # newest version
    sys.exit("R isn't installed (no Rscript found). Install R from cran.r-project.org, then run this again.")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--no-open", action="store_true", help="don't open the report")
    a = ap.parse_args()
    export_inputs()
    r = subprocess.run([find_rscript(), "--vanilla", str(ROOT / "tools" / "ladder_sims.R"), str(ROOT)])
    if r.returncode:
        sys.exit(r.returncode)
    print("report:", REPORT)
    if not a.no_open:
        os.startfile(REPORT)


if __name__ == "__main__":
    main()
