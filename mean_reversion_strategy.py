# %% [markdown]
# # Mean Reversion Strategy - Interaktiv Notebook & Live Telegram Scanner
# Kør cellerne enkeltvis med **Shift + Enter** eller klik på **Run Cell** over hver sektion.

# %% 1. IMPORTER BIBLIOTEKER
import time
import ssl
import urllib.request
import urllib.parse
import json
import numpy as np
import pandas as pd
import yfinance as yf
import matplotlib.pyplot as plt
from datetime import datetime, timezone

print("Biblioteker indlæst!")

# %% 2. TELEGRAM KONFIGURATION (Henter automatisk fra lokal .env-fil)
import os
import ssl
import urllib.request
import urllib.parse
import json


def _load_env_file(env_path: str):
    if not os.path.exists(env_path):
        return
    with open(env_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


_base_dir = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
_load_env_file(os.path.join(_base_dir, ".env"))

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")


def send_telegram_alert(message: str):
    """
    Sender en live push-notifikation til din telefon via Telegram API.
    Håndterer automatisk macOS Python SSL-certifikater.
    """
    token = str(TELEGRAM_BOT_TOKEN).strip()
    chat_id = str(TELEGRAM_CHAT_ID).strip()

    if not token or not chat_id or "your_" in token:
        print("\n[Info] Telegram er ikke konfigureret endnu. Kopier .env.example til .env og indsæt dine nøgler.")
        return False

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = urllib.parse.urlencode({
        "chat_id": chat_id,
        "text": message,
        "parse_mode": "Markdown"
    }).encode("utf-8")

    # Opret SSL-kontekst der undgår macOS Python 3.14 SSL-certifikatfejl
    ssl_ctx = ssl.create_default_context()
    ssl_ctx.check_hostname = False
    ssl_ctx.verify_mode = ssl.CERT_NONE

    try:
        req = urllib.request.Request(url, data=payload)
        with urllib.request.urlopen(req, timeout=10, context=ssl_ctx) as response:
            res = json.loads(response.read().decode("utf-8"))
            if res.get("ok"):
                print("--> [Telegram] Push-besked sendt til din telefon!")
                return True
    except Exception as e:
        print(f"--> [Telegram Fejl] Kunne ikke sende besked: {e}")
    return False


# Test-knap: fjern '#' herunder for at sende en testbesked til Telegram
# send_telegram_alert("🚀 *Test fra Python!* Din Quant Mean Reversion scanner er nu forbundet.")

# %% 3. VÆLG AKTIV OG HENT DATA TIL BACKTEST
# Prøv at skifte aktiv: "^GDAXI" (DAX 40), "^GSPC" (S&P 500), "EURUSD=X" (EUR/USD), "BTC-USD" (Bitcoin)
TICKER = "^GDAXI"
INTERVAL = "1d"    # "1d" for dagsdata, "1h" for time-data, "15m" for 15-minutters data
PERIOD = "5y"      # "5y" for 5 år, "730d" for 2 år (1h), "60d" for 15m
SPREAD_BPS = 0.5   # 0.5 basispunkter = Trade Nation spread på DAX

print(f"Henter data for {TICKER} ({INTERVAL})...")
df = yf.download(TICKER, interval=INTERVAL, period=PERIOD, progress=False, auto_adjust=True)

if isinstance(df.columns, pd.MultiIndex):
    df.columns = df.columns.get_level_values(0)

df = df[["Open", "High", "Low", "Close"]].dropna().copy()
print(f"Hentet {len(df)} rækker. Seneste lukkekurs: {df['Close'].iloc[-1]:.2f}")
df.tail()

# %% 4. BEREGN LOG RETURNS OG Z-SCORE
# Log returns som i MemLabs-videoen: r_t = ln(P_t / P_{t-1})
df["log_return"] = np.log(df["Close"] / df["Close"].shift(1))
df["log_return_lag1"] = df["log_return"].shift(1)

# Forrige retning: -1 hvis den faldt i går, +1 hvis den steg
df["prev_direction"] = np.where(df["log_return_lag1"] > 0, 1, -1)

# Z-Score i forhold til 20 perioders glidende gennemsnit
LOOKBACK = 20
rolling_mean = df["Close"].rolling(window=LOOKBACK).mean()
rolling_std = df["Close"].rolling(window=LOOKBACK).std()
df["z_score"] = (df["Close"] - rolling_mean) / rolling_std
df["z_score_lag1"] = df["z_score"].shift(1)

# ATR (14 perioder) til stop-loss og take-profit
high_low = df["High"] - df["Low"]
high_close = (df["High"] - df["Close"].shift(1)).abs()
low_close = (df["Low"] - df["Close"].shift(1)).abs()
tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
df["ATR"] = tr.rolling(window=14).mean()

df = df.dropna()
print("Beregnede kolonner:")
df[["Close", "log_return", "prev_direction", "z_score", "ATR"]].tail()

# %% 5. DEFINER SIGNALER OG DEL I IN-SAMPLE / OUT-OF-SAMPLE
Z_THRESHOLD = 1.5

# Signal 1: Ren 1-bar reversal (alt hvad der gik ned, satser vi på går op)
df["sig_pure_rev"] = -1 * df["prev_direction"]

# Signal 2: Z-score filter (vi handler kun, når prisen afviger mere end 1.5 standardafvigelse)
df["sig_zscore"] = np.where(
    df["z_score_lag1"] < -Z_THRESHOLD, 1,
    np.where(df["z_score_lag1"] > Z_THRESHOLD, -1, 0)
)

# 75% In-Sample (træning/historik) og 25% Out-of-Sample (sandhedstest)
split_idx = int(len(df) * 0.75)
df_in = df.iloc[:split_idx]
df_out = df.iloc[split_idx:]

print(f"Data opdelt: In-Sample = {len(df_in)} bars, Out-of-Sample = {len(df_out)} bars")

# %% 6. EVALUER PERFORMANCE PÅ OUT-OF-SAMPLE
cost_per_trade = SPREAD_BPS / 10000.0

active_trades = df_out["sig_zscore"] != 0
gross_returns = df_out["sig_zscore"] * df_out["log_return"]
net_returns = np.where(active_trades, gross_returns - cost_per_trade, 0.0)

n_trades = int(active_trades.sum())
win_rate = (net_returns[active_trades] > 0).mean() * 100
annual_factor = 252 if INTERVAL == "1d" else 252 * 8
net_sharpe = (net_returns.mean() / net_returns.std()) * np.sqrt(annual_factor)
total_return_pct = (np.exp(net_returns.sum()) - 1) * 100

print("=" * 50)
print(f"OUT-OF-SAMPLE RESULTAT FOR {TICKER} (Z-Score > {Z_THRESHOLD}):")
print(f"Antal trades:    {n_trades}")
print(f"Win Rate:        {win_rate:.2f}%")
print(f"Net Sharpe:      {net_sharpe:.2f}")
print(f"Samlet Netto %:  {total_return_pct:.2f}%")
print("=" * 50)

# %% 7. PLOT AFKASTKURVE (EQUITY CURVE)
equity_curve = pd.Series(np.cumsum(net_returns), index=df_out.index)

plt.figure(figsize=(10, 5))
plt.plot(equity_curve * 100, label=f"Netto Akkumuleret Afkast ({TICKER})", color="#007acc", linewidth=2)
plt.title(f"Out-of-Sample Equity Curve: {TICKER} Mean Reversion (Z > {Z_THRESHOLD})")
plt.xlabel("Dato")
plt.ylabel("Akkumuleret afkast (%)")
plt.grid(True, linestyle="--", alpha=0.5)
plt.legend()
plt.tight_layout()
plt.show()

# %% 8. LIVE SCANNER TIL DAX 40 & S&P 500
WATCHLIST = {
    "DAX 40": "^GDAXI",
    "S&P 500": "^GSPC",
}


def scan_markets_once(interval: str = "15m", z_threshold: float = 1.5, sent_signals: dict = None):
    """
    Scanner alle aktiver på vores watchlist. Hvis Z-score er uden for +/- z_threshold
    på den seneste lukkede bar, sendes en Telegram-besked til din telefon.
    """
    if sent_signals is None:
        sent_signals = {}

    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    print(f"\n--- Scanner markeder ({now_str}) | Interval: {interval} ---")

    for name, ticker in WATCHLIST.items():
        try:
            data = yf.download(ticker, interval=interval, period="30d", progress=False, auto_adjust=True)
            if data.empty:
                continue
            if isinstance(data.columns, pd.MultiIndex):
                data.columns = data.columns.get_level_values(0)

            data = data[["Open", "High", "Low", "Close"]].dropna()

            # Beregn Z-score og ATR
            r_mean = data["Close"].rolling(20).mean()
            r_std = data["Close"].rolling(20).std()
            data["z"] = (data["Close"] - r_mean) / r_std

            hl = data["High"] - data["Low"]
            hc = (data["High"] - data["Close"].shift(1)).abs()
            lc = (data["Low"] - data["Close"].shift(1)).abs()
            tr = pd.concat([hl, hc, lc], axis=1).max(axis=1)
            data["atr"] = tr.rolling(14).mean()

            last = data.iloc[-1]
            bar_time = str(data.index[-1])
            price = float(last["Close"])
            z_val = float(last["z"])
            atr = float(last["atr"])

            print(f"[{name:7s}] Pris: {price:10.4f} | Z-Score: {z_val:+5.2f} | ATR: {atr:.4f}")

            # Tjek om der er signal, og undgå at sende samme bar-signal to gange
            signal_key = f"{name}_{bar_time}"
            if signal_key in sent_signals:
                continue

            if z_val <= -z_threshold:
                sl = price - 1.5 * atr
                tp = price + 1.5 * atr
                msg = (
                    f"🟢 *KØB SIGNAL (Mean Reversion)*\n"
                    f"*Aktiv:* {name} ({interval})\n"
                    f"*Pris:* {price:.2f}\n"
                    f"*Z-Score:* {z_val:+.2f} (Oversolgt)\n"
                    f"*Stop-Loss:* {sl:.2f}\n"
                    f"*Take-Profit:* {tp:.2f}\n"
                    f"*Tid:* {bar_time}"
                )
                print(f"  >>> SIGNAL! {name} er oversolgt (Z={z_val:.2f})")
                send_telegram_alert(msg)
                sent_signals[signal_key] = True

            elif z_val >= z_threshold:
                sl = price + 1.5 * atr
                tp = price - 1.5 * atr
                msg = (
                    f"🔴 *SÆLG SIGNAL (Mean Reversion)*\n"
                    f"*Aktiv:* {name} ({interval})\n"
                    f"*Pris:* {price:.2f}\n"
                    f"*Z-Score:* {z_val:+.2f} (Overkøbt)\n"
                    f"*Stop-Loss:* {sl:.2f}\n"
                    f"*Take-Profit:* {tp:.2f}\n"
                    f"*Tid:* {bar_time}"
                )
                print(f"  >>> SIGNAL! {name} er overkøbt (Z={z_val:.2f})")
                send_telegram_alert(msg)
                sent_signals[signal_key] = True

        except Exception as e:
            print(f"[!] Fejl ved {name}: {e}")

    return sent_signals


# Kør ét enkelt tjek med det samme:
sent_cache = scan_markets_once(interval="15m", z_threshold=1.5)

# %% 9. START AUTOMATISK OVERVÅGNING (Kører hvert 5. minut i baggrunden)
# Når du kører denne celle, tjekker den markedet automatisk hvert 5. minut og sender Telegram-besked ved signal.
# Tryk på "Stop" (firkanten) i VS Code for at afbryde loopet.

SCAN_INTERVAL_SECONDS = 300  # 300 sekunder = 5 minutter

print("Starter automatisk overvågning... (Tryk Stop i VS Code for at afslutte)")
while True:
    sent_cache = scan_markets_once(interval="15m", z_threshold=1.5, sent_signals=sent_cache)
    time.sleep(SCAN_INTERVAL_SECONDS)
