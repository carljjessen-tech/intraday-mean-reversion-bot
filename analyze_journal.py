"""
Trading Journal Analyse & Performance Dashboard
================================================
Læser din trading_journal.csv, beregner statistik på dine manuelle trades
(Win Rate, Expected Value i R, P&L per aktiv, Z-score sammenhæng) og
plotter din personlige Equity Curve.

Kørsel i terminal eller VS Code:
    python3 analyze_journal.py
"""

# %% 1. IMPORTER BIBLIOTEKER & INDLÆS JOURNAL
import os
import pandas as pd
import numpy as np
import matplotlib.pyplot as plt

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
JOURNAL_FILE = os.path.join(SCRIPT_DIR, "trading_journal.csv")

if not os.path.exists(JOURNAL_FILE):
    print(f"[!] Fandt ikke {JOURNAL_FILE}. Log din første trade via Telegram (/open) først!")
else:
    df = pd.read_csv(JOURNAL_FILE)
    print(f"Indlæste {len(df)} trades fra {JOURNAL_FILE}:\n")
    print(df.to_string(index=False))

# %% 2. PERFORMANCE STATISTIK PÅ LUKKEDE TRADES
if os.path.exists(JOURNAL_FILE):
    closed = df[df["status"] == "CLOSED"].copy()
    if closed.empty:
        print("\nIngen lukkede trades endnu. Luk en trade med /close i Telegram for at se statistik.")
    else:
        closed["pnl_points"] = pd.to_numeric(closed["pnl_points"], errors="coerce").fillna(0.0)
        closed["r_multiple"] = pd.to_numeric(closed["r_multiple"], errors="coerce").fillna(0.0)

        n_trades = len(closed)
        wins = (closed["pnl_points"] > 0).sum()
        losses = (closed["pnl_points"] <= 0).sum()
        win_rate = (wins / n_trades) * 100
        avg_r = closed["r_multiple"].mean()
        total_r = closed["r_multiple"].sum()
        total_pts = closed["pnl_points"].sum()

        print("\n" + "=" * 55)
        print("SAMLET TRADING PERFORMANCE (MANUEL CONVICTION LOG)")
        print("=" * 55)
        print(f"Antal lukkede trades:      {n_trades} ({wins} W / {losses} L)")
        print(f"Win Rate:                  {win_rate:.1f}%")
        print(f"Samlet P&L (Point):        {total_pts:+.2f} pts")
        print(f"Samlet R-afkast:           {total_r:+.2f} R")
        print(f"Expected Value (Gns. R):   {avg_r:+.2f} R pr. trade")
        print("=" * 55)

        print("\nOpdeling pr. aktiv:")
        by_asset = closed.groupby("asset").agg(
            Trades=("trade_id", "count"),
            Win_Rate_Pct=("pnl_points", lambda x: round((x > 0).mean() * 100, 1)),
            Total_Points=("pnl_points", "sum"),
            Total_R=("r_multiple", "sum"),
            Avg_R=("r_multiple", lambda x: round(x.mean(), 2)),
        )
        print(by_asset.to_string())

        # %% 3. PLOT EQUITY CURVE (I R-MULTIPLER OG POINT)
        closed["cum_r"] = closed["r_multiple"].cumsum()
        closed["cum_points"] = closed["pnl_points"].cumsum()

        fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12, 4.5))

        ax1.plot(range(1, n_trades + 1), closed["cum_r"], marker="o", color="#007acc", linewidth=2)
        ax1.axhline(0, color="gray", linestyle="--", alpha=0.6)
        ax1.set_title("Akkumuleret Afkast i R-Multipler (Risiko-justeret)")
        ax1.set_xlabel("Trade #")
        ax1.set_ylabel("Kumuleret R")
        ax1.grid(True, linestyle="--", alpha=0.4)

        ax2.plot(range(1, n_trades + 1), closed["cum_points"], marker="s", color="#28a745", linewidth=2)
        ax2.axhline(0, color="gray", linestyle="--", alpha=0.6)
        ax2.set_title("Akkumuleret Afkast i Indeks-Point")
        ax2.set_xlabel("Trade #")
        ax2.set_ylabel("Kumulerede Point")
        ax2.grid(True, linestyle="--", alpha=0.4)

        plt.tight_layout()
        plt.show()
