"""
Live Real-Time Scanner & Trading Journal Bot for DAX 40 & S&P 500
=================================================================
- Scanner DAX 40 & S&P 500 hvert 3. minut for statistisk mean reversion.
- Sender automatisk signal (Køb/Sælg med Entry, Stop-Loss og Take-Profit) til Telegram.
- PAUSER AUTOMATISKE SIGNALER når du har en åben trade i logbogen (så du ikke spammes),
  indtil du lukker din trade med /close!
- Indbygget Trading Journal (gemmer i trading_journal.csv):
    * /status        -> Viser om scanneren kører + aktuelle Z-scores + åbne trades
    * /scan          -> Tvinger en ny scanning med det samme og sender fuld status på Z-score & ATR
    * /open ...      -> Åbner og logger en ny trade (og sætter auto-signaler på pause)
    * /close ...     -> Lukker en trade, udregner P&L (point og R-multipel) og genaktiverer auto-signaler
    * /stats         -> Sender din samlede statistik (Win Rate, Avg R, EV, osv.) i Telegram
    * /journal       -> Viser dine seneste 5 trades

Kørsel i terminal:
    cd ~/Documents/GitHub/Trading
    caffeinate -i python3 live_scanner.py
"""

import os
import time
import ssl
import urllib.request
import urllib.parse
import json
import pandas as pd
import yfinance as yf
from datetime import datetime, timezone

# ==============================================================================
# 1. KONFIGURATION (Henter automatisk nøgler fra lokal .env-fil)
# ==============================================================================
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))


def _load_env_file(env_path: str):
    """Indlæser KEY=VALUE fra en lokal .env-fil uden eksterne afhængigheder."""
    if not os.path.exists(env_path):
        return
    with open(env_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val


_load_env_file(os.path.join(SCRIPT_DIR, ".env"))

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
    raise RuntimeError(
        "Manglende TELEGRAM_BOT_TOKEN eller TELEGRAM_CHAT_ID. "
        "Kopier .env.example til .env og indsæt dine egne Telegram-nøgler."
    )

WATCHLIST = {
    "DAX 40": "^GDAXI",
    "S&P 500": "^GSPC",
    "US Tech 100 (QQQ)": "QQQ",
}

INTERVAL = "15m"         # 15-minutters bars
Z_THRESHOLD = 1.5        # Tærskel for signal (+/- 1.5 standardafvigelser)
SCAN_DELAY_SECONDS = 180 # Scanner markeder hvert 3. minut (180 sekunder)

# CSV-fil til din handelslog (gemmes i samme mappe som dette script)
JOURNAL_FILE = os.path.join(SCRIPT_DIR, "trading_journal.csv")


# ==============================================================================
# 2. TRADING JOURNAL (CSV LOGBOG & ANALYSE)
# ==============================================================================
JOURNAL_COLUMNS = [
    "trade_id",
    "status",          # OPEN eller CLOSED
    "open_time_utc",
    "close_time_utc",
    "asset",           # DAX 40 eller S&P 500
    "direction",       # BUY eller SELL
    "entry_price",
    "stop_loss",
    "take_profit",
    "z_score_entry",
    "atr_entry",
    "exit_price",
    "pnl_points",      # Gevinst/tab i indeks-point
    "r_multiple",      # Gevinst/tab i forhold til din risiko (1R = afstand til Stop-Loss)
    "entry_note",      # Din tanke/conviction ved indgang
    "exit_note",       # Din evaluering ved udgang
    "reflection_note", # Efterfølgende refleksion/tanker om analyse & eksekvering
]


def load_journal() -> pd.DataFrame:
    """
    Indlæser trading_journal.csv med dtype=object så tomme kolonner ikke
    fejlagtigt tolkes som float64 af nyere pandas (undgår LossySetitemError).
    """
    if not os.path.exists(JOURNAL_FILE):
        df = pd.DataFrame(columns=JOURNAL_COLUMNS, dtype=object)
        df.to_csv(JOURNAL_FILE, index=False)
        return df
    df = pd.read_csv(JOURNAL_FILE, dtype=object, keep_default_na=False)
    for col in JOURNAL_COLUMNS:
        if col not in df.columns:
            df[col] = ""
    return df[JOURNAL_COLUMNS].astype(object)


def save_journal(df: pd.DataFrame):
    """Gemmer logbogen til trading_journal.csv."""
    df.to_csv(JOURNAL_FILE, index=False)


def get_open_trades() -> pd.DataFrame:
    """Returnerer alle åbne trades i logbogen."""
    df = load_journal()
    if df.empty:
        return pd.DataFrame(columns=JOURNAL_COLUMNS)
    return df[df["status"] == "OPEN"]


def parse_asset_name(raw_asset: str) -> str:
    """Genkender dax, sp500, us500, qqq, nasdaq, ndx osv."""
    a = raw_asset.strip().upper()
    if a in ["DAX", "DAX40", "DE40", "GER40"]:
        return "DAX 40"
    if a in ["SP500", "S&P500", "S&P", "SPX", "US500"]:
        return "S&P 500"
    if a in ["QQQ", "NDX", "NASDAQ", "US100", "USTECH", "USTECH100", "TECH100"]:
        return "US Tech 100 (QQQ)"
    return raw_asset.upper()


def log_open_trade(cmd_text: str, latest_data: dict) -> str:
    """
    Parser kommandoen:
    /open <aktiv> <buy/sell> <entry> [sl] [tp] [note]
    Eksempel 1 (kort): /open dax sell 25972 God modstand ved toppen
    Eksempel 2 (med egne SL/TP): /open dax sell 25972 26070 25880 Afventer fald
    """
    parts = cmd_text.strip().split()
    if len(parts) < 4:
        return (
            "⚠️ *Forkert format til /open*\n\n"
            "Brug:\n"
            "`/open <aktiv> <buy/sell> <entry> [note]`\n"
            "eller:\n"
            "`/open <aktiv> <buy/sell> <entry> <sl> <tp> [note]`\n\n"
            "*Eksempler:*\n"
            "`/open dax sell 25972 Fin afvisning ved toppen`\n"
            "`/open sp500 buy 7375 7350 7400 Købt ved åbning`"
        )

    asset = parse_asset_name(parts[1])
    raw_dir = parts[2].upper()
    if raw_dir in ["BUY", "LONG", "KØB", "B"]:
        direction = "BUY"
    elif raw_dir in ["SELL", "SHORT", "SÆLG", "S"]:
        direction = "SELL"
    else:
        return "⚠️ Retning skal være `buy` eller `sell`."

    try:
        entry_price = float(parts[3].replace(",", "."))
    except ValueError:
        return "⚠️ Entry-prisen skal være et tal (f.eks. `25972`)."

    mkt = latest_data.get(asset, {})
    z_entry = round(float(mkt.get("z_score", 0.0)), 2) if mkt else 0.0
    atr_entry = round(float(mkt.get("atr", 0.0)), 2) if mkt else 0.0

    sl_price = None
    tp_price = None
    note_start_idx = 4

    if len(parts) >= 6:
        try:
            sl_candidate = float(parts[4].replace(",", "."))
            tp_candidate = float(parts[5].replace(",", "."))
            sl_price = sl_candidate
            tp_price = tp_candidate
            note_start_idx = 6
        except ValueError:
            pass

    if sl_price is None or tp_price is None:
        if atr_entry > 0:
            if direction == "BUY":
                sl_price = round(entry_price - 1.5 * atr_entry, 2)
                tp_price = round(entry_price + 1.5 * atr_entry, 2)
            else:
                sl_price = round(entry_price + 1.5 * atr_entry, 2)
                tp_price = round(entry_price - 1.5 * atr_entry, 2)
        else:
            sl_price = 0.0
            tp_price = 0.0

    entry_note = " ".join(parts[note_start_idx:]) if len(parts) > note_start_idx else ""

    df = load_journal()
    next_id = 1 if df.empty else int(pd.to_numeric(df["trade_id"]).max()) + 1
    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    new_row = {
        "trade_id": str(next_id),
        "status": "OPEN",
        "open_time_utc": now_utc,
        "close_time_utc": "",
        "asset": asset,
        "direction": direction,
        "entry_price": f"{entry_price:.2f}",
        "stop_loss": f"{sl_price:.2f}",
        "take_profit": f"{tp_price:.2f}",
        "z_score_entry": f"{z_entry:.2f}",
        "atr_entry": f"{atr_entry:.2f}",
        "exit_price": "",
        "pnl_points": "",
        "r_multiple": "",
        "entry_note": entry_note,
        "exit_note": "",
        "reflection_note": "",
    }

    df = pd.concat([df, pd.DataFrame([new_row], dtype=object)], ignore_index=True)
    save_journal(df)

    return (
        f"📝 *Trade #{next_id} er åbnet og logget!*\n\n"
        f"• *Aktiv:* {asset} ({direction})\n"
        f"• *Entry:* `{entry_price:.2f}`\n"
        f"• *Stop-Loss:* `{sl_price:.2f}`\n"
        f"• *Take-Profit:* `{tp_price:.2f}`\n"
        f"• *Model ved entry:* Z = `{z_entry:+.2f}` | ATR = `{atr_entry:.2f}`\n"
        f"• *Din note:* _{entry_note if entry_note else 'Ingen note'}_\n\n"
        f"🔕 *Automatiske signal-alarmer er nu sat på pause*, mens du er i denne trade.\n"
        f"• Skriv `/scan` når som helst for at tjekke nuværende Z-score & ATR.\n"
        f"• Skriv `/close KURS [din kommentar]` når du har lukket handlen."
    )


def log_close_trade(cmd_text: str) -> str:
    """
    Lukker den seneste åbne trade (eller et specifikt trade_id).
    Format 1 (lukker nyeste åbne trade): /close <exit_kurs> [note]
    Format 2 (lukker specifikt ID):     /close <id> <exit_kurs> [note]
    """
    parts = cmd_text.strip().split()
    if len(parts) < 2:
        return (
            "⚠️ *Forkert format til /close*\n\n"
            "Brug:\n"
            "`/close <exit_kurs> [note]`\n\n"
            "*Eksempel:*\n"
            "`/close 25895 Ramte næsten TP, tog profit før støtteniveau`"
        )

    df = load_journal()
    open_trades = df[df["status"] == "OPEN"]
    if open_trades.empty:
        return "ℹ️ Du har ingen åbne trades i logbogen lige nu. Brug `/open` først."

    trade_idx = None
    exit_price = None
    note_start_idx = 2

    open_ids = [int(x) for x in open_trades["trade_id"].values]
    if len(parts) >= 3 and parts[1].isdigit() and int(parts[1]) in open_ids:
        try:
            candidate_exit = float(parts[2].replace(",", "."))
            t_id = int(parts[1])
            trade_idx = df[df["trade_id"].astype(int) == t_id].index[0]
            exit_price = candidate_exit
            note_start_idx = 3
        except ValueError:
            pass

    if trade_idx is None:
        try:
            exit_price = float(parts[1].replace(",", "."))
            trade_idx = open_trades.index[-1]
            note_start_idx = 2
        except ValueError:
            return "⚠️ Exit-kursen skal være et tal (f.eks. `/close 25890 Ramte TP`)."

    exit_note = " ".join(parts[note_start_idx:]) if len(parts) > note_start_idx else ""

    row = df.loc[trade_idx]
    t_id = int(row["trade_id"])
    asset = row["asset"]
    direction = row["direction"]
    entry_price = float(row["entry_price"])
    sl_price = float(row["stop_loss"]) if str(row["stop_loss"]).strip() != "" else 0.0

    if direction == "BUY":
        pnl_pts = round(exit_price - entry_price, 2)
    else:
        pnl_pts = round(entry_price - exit_price, 2)

    risk_pts = abs(entry_price - sl_price) if sl_price > 0 else 0.0
    r_mult = round(pnl_pts / risk_pts, 2) if risk_pts > 0 else 0.0

    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    df.loc[trade_idx, "status"] = "CLOSED"
    df.loc[trade_idx, "close_time_utc"] = str(now_utc)
    df.loc[trade_idx, "exit_price"] = f"{exit_price:.2f}"
    df.loc[trade_idx, "pnl_points"] = f"{pnl_pts:.2f}"
    df.loc[trade_idx, "r_multiple"] = f"{r_mult:.2f}"
    df.loc[trade_idx, "exit_note"] = str(exit_note)
    save_journal(df)

    remaining_open = len(df[df["status"] == "OPEN"])
    resume_notice = (
        "🔔 *Automatiske signal-alarmer er nu aktive igen!*"
        if remaining_open == 0
        else f"🔕 _Du har stadig {remaining_open} åben trade, så automatiske alarmer er fortsat på pause._"
    )

    emoji = "✅" if pnl_pts >= 0 else "❌"
    return (
        f"{emoji} *Trade #{t_id} Lukket & Gemt i CSV!*\n\n"
        f"• *Aktiv:* {asset} ({direction})\n"
        f"• *Entry -> Exit:* `{entry_price:.2f}` -> `{exit_price:.2f}`\n"
        f"• *Resultat (Point):* `{pnl_pts:+.2f} pts`\n"
        f"• *R-Multipel:* `{r_mult:+.2f} R`\n"
        f"• *Exit note:* _{exit_note if exit_note else 'Ingen note'}_\n\n"
        f"{resume_notice}"
    )


def get_journal_stats() -> str:
    """Beregner samlet performance-statistik fra trading_journal.csv."""
    df = load_journal()
    if df.empty:
        return "📊 *Trading Journal er tom endnu.*\nLog din første trade med `/open`!"

    open_count = int((df["status"] == "OPEN").sum())
    closed = df[df["status"] == "CLOSED"].copy()

    if closed.empty:
        return f"📊 Du har *{open_count} åben trade*, men ingen lukkede trades endnu."

    closed["pnl_points"] = pd.to_numeric(closed["pnl_points"], errors="coerce").fillna(0.0)
    closed["r_multiple"] = pd.to_numeric(closed["r_multiple"], errors="coerce").fillna(0.0)

    n_closed = len(closed)
    wins = int((closed["pnl_points"] > 0).sum())
    win_rate = (wins / n_closed) * 100.0
    total_pts = closed["pnl_points"].sum()
    total_r = closed["r_multiple"].sum()
    avg_r = closed["r_multiple"].mean()

    # Opdeling pr. aktiv
    asset_lines = []
    for asset_name, grp in closed.groupby("asset"):
        a_n = len(grp)
        a_w = int((grp["pnl_points"] > 0).sum())
        a_pts = grp["pnl_points"].sum()
        a_r = grp["r_multiple"].sum()
        asset_lines.append(f"• *{asset_name}:* {a_n} trades ({a_w}W/{a_n - a_w}L) | `{a_pts:+.2f} pts` (`{a_r:+.2f} R`)")

    asset_breakdown = "\n".join(asset_lines)

    # Bemærk: Ingen u-escapede '_' i kursiv tekst (så Telegrams Markdown parser aldrig afviser beskeden!)
    return (
        f"📊 *Din Personlige Trading Statistik*\n\n"
        f"• *Lukkede trades:* {n_closed} ({open_count} åbne)\n"
        f"• *Win Rate:* `{win_rate:.1f}%` ({wins} vundne / {n_closed - wins} tabte)\n"
        f"• *Samlet P&L:* `{total_pts:+.2f} point`\n"
        f"• *Samlet R-afkast:* `{total_r:+.2f} R`\n"
        f"• *Expected Value (Gns. R pr. trade):* `{avg_r:+.2f} R`\n\n"
        f"*Opdeling pr. aktiv:*\n"
        f"{asset_breakdown}\n\n"
        f"📁 Fil: `trading_journal.csv`"
    )


def add_trade_note(cmd_text: str) -> str:
    """
    Tilføjer en ekstra refleksion/eftertanke til en eksisterende trade i logbogen.
    Format 1 (seneste trade):      /note <din refleksion>
    Format 2 (specifikt trade ID): /note <trade_id> <din refleksion>
    """
    parts = cmd_text.strip().split()
    if len(parts) < 2:
        return (
            "⚠️ *Forkert format til /note*\n\n"
            "Brug:\n"
            "`/note <din refleksion>` (tilføjer til seneste trade)\n"
            "eller:\n"
            "`/note <trade_id> <din refleksion>` (tilføjer til en bestemt trade)\n\n"
            "*Eksempler:*\n"
            "`/note Analysen holdt, markedet faldt 4% efter mit stop-loss`\n"
            "`/note 10 Stop-loss sad for stramt i forhold til volatiliteten`"
        )

    df = load_journal()
    if df.empty:
        return "ℹ️ Din logbog er tom endnu. Log en trade med `/open` først."

    trade_idx = None
    note_text = ""

    all_ids = [int(x) for x in df["trade_id"].values if str(x).strip().isdigit()]
    if len(parts) >= 3 and parts[1].isdigit() and int(parts[1]) in all_ids:
        t_id = int(parts[1])
        trade_idx = df[df["trade_id"].astype(int) == t_id].index[0]
        note_text = " ".join(parts[2:])
    else:
        trade_idx = df.index[-1]
        t_id = int(df.loc[trade_idx, "trade_id"])
        note_text = " ".join(parts[1:])

    if not note_text.strip():
        return "⚠️ Skriv en tekst efter `/note`."

    existing_note = str(df.loc[trade_idx, "reflection_note"]).strip()
    now_date = datetime.now(timezone.utc).strftime("%d-%b %H:%M UTC")
    stamped_note = f"[{now_date}] {note_text.strip()}"

    if existing_note:
        updated_note = f"{existing_note} | {stamped_note}"
    else:
        updated_note = stamped_note

    df.loc[trade_idx, "reflection_note"] = updated_note
    save_journal(df)

    asset = df.loc[trade_idx, "asset"]
    direction = df.loc[trade_idx, "direction"]
    clean_preview = note_text.strip().replace("_", "-")

    return (
        f"🧠 *Refleksion gemt på Trade #{t_id} ({asset} {direction})!*\n\n"
        f"• *Tilføjet note:* _{clean_preview}_\n\n"
        f"📁 Gemt i kolonnen `reflection_note` i `trading_journal.csv`."
    )


def get_recent_journal() -> str:
    """Viser de seneste 5 trades i logbogen."""
    df = load_journal()
    if df.empty:
        return "📒 *Ingen trades logget endnu.*"

    recent = df.tail(5)
    lines = ["📒 *Seneste 5 trades i din logbog:*\n"]
    for _, r in recent.iterrows():
        pnl_val = float(r["pnl_points"]) if str(r["pnl_points"]).strip() != "" else 0.0
        r_val = float(r["r_multiple"]) if str(r["r_multiple"]).strip() != "" else 0.0
        st = "🟢 OPEN" if r["status"] == "OPEN" else ("✅ WIN" if pnl_val >= 0 else "❌ LOSS")
        pnl_str = f" | `{pnl_val:+.1f} pts ({r_val:+.2f}R)`" if r["status"] == "CLOSED" else ""
        note_str = r["exit_note"] if r["status"] == "CLOSED" and str(r["exit_note"]).strip() != "" else r["entry_note"]
        clean_note = str(note_str).replace("_", "-") if note_str else "-"
        refl_str = str(r.get("reflection_note", "")).strip()
        refl_line = f"\n  Refleksion: _{refl_str.replace('_', '-')}_" if refl_str else ""
        lines.append(
            f"*#{int(r['trade_id'])} {r['asset']} ({r['direction']})* - {st}\n"
            f"  Entry: `{float(r['entry_price']):.2f}`{pnl_str}\n"
            f"  Note: _{clean_note}_{refl_line}"
        )
    return "\n\n".join(lines)


# ==============================================================================
# 3. TELEGRAM API HJÆLPEFUNKTIONER
# ==============================================================================
def create_ssl_context():
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def send_telegram(message: str) -> bool:
    """
    Sender en besked til din Telegram-chat.
    Hvis Telegrams Markdown-parser brokker sig over specialtegn (HTTP 400),
    sendes beskeden automatisk som almindelig tekst som fallback!
    """
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = urllib.parse.urlencode({
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message,
        "parse_mode": "Markdown"
    }).encode("utf-8")

    try:
        req = urllib.request.Request(url, data=payload)
        with urllib.request.urlopen(req, timeout=10, context=create_ssl_context()) as response:
            res = json.loads(response.read().decode("utf-8"))
            return res.get("ok", False)
    except Exception as e:
        # Fallback uden Markdown, hvis der var en u-matchet '_' eller '*' i teksten
        try:
            plain_text = message.replace("*", "").replace("`", "").replace("_", "")
            fallback_payload = urllib.parse.urlencode({
                "chat_id": TELEGRAM_CHAT_ID,
                "text": plain_text,
            }).encode("utf-8")
            req2 = urllib.request.Request(url, data=fallback_payload)
            with urllib.request.urlopen(req2, timeout=10, context=create_ssl_context()) as response2:
                res2 = json.loads(response2.read().decode("utf-8"))
                return res2.get("ok", False)
        except Exception as e2:
            print(f"[!] Telegram send-fejl: {e} / Fallback fejl: {e2}")
            return False


def get_telegram_updates(offset: int) -> tuple[list, int]:
    """Henter nye indkomne beskeder fra dig på Telegram."""
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/getUpdates?offset={offset}&timeout=1"
    try:
        req = urllib.request.Request(url)
        with urllib.request.urlopen(req, timeout=5, context=create_ssl_context()) as response:
            data = json.loads(response.read().decode("utf-8"))
            if data.get("ok"):
                results = data.get("result", [])
                new_offset = offset
                if results:
                    new_offset = results[-1]["update_id"] + 1
                return results, new_offset
    except Exception:
        pass
    return [], offset


def format_status_message(latest_data: dict, title: str = "✅ *Scanner Status: Alt kører som det skal!*") -> str:
    """Formaterer en komplet oversigt over de seneste tal fra scanningen samt eventuelle åbne trades."""
    now_str = datetime.now(timezone.utc).strftime("%H:%M:%S UTC")
    open_trades = get_open_trades()
    has_open = not open_trades.empty

    alarm_mode = (
        f"🔕 *Sat på pause* (Du har {len(open_trades)} åben trade)"
        if has_open
        else "🔔 *Aktiv* (Sender signal ved Z > +/- 1.5)"
    )

    status_text = (
        f"{title}\n\n"
        f"⏱ *Uret i skyen:* {now_str}\n"
        f"📡 *Auto-alarmer:* {alarm_mode}\n\n"
        f"*Seneste markedsdata ({INTERVAL} bars):*\n"
    )

    if not latest_data:
        status_text += "• Ingen markedsdata hentet endnu...\n"
    else:
        for name, d in latest_data.items():
            market_state = "🟢 Åbent" if d["is_open"] else "⚪️ Lukket"
            z_val = d["z_score"]
            price = d["price"]
            atr = d["atr"]

            if z_val >= Z_THRESHOLD:
                sig_info = f"🔴 Overkøbt (SL: `{price + 1.5*atr:.2f}` | TP: `{price - 1.5*atr:.2f}`)"
            elif z_val <= -Z_THRESHOLD:
                sig_info = f"🟢 Oversolgt (SL: `{price - 1.5*atr:.2f}` | TP: `{price + 1.5*atr:.2f}`)"
            else:
                sig_info = "Inden for normalområdet"

            status_text += (
                f"• *{name}* ({market_state})\n"
                f"  Kurs: `{price:.2f}` | Z-Score: `{z_val:+.2f}` | ATR: `{atr:.2f}`\n"
                f"  Status: {sig_info}\n"
                f"  Bar: `{d['bar_time']}`\n\n"
            )

    if has_open:
        status_text += "📌 *Din åbne position lige nu:*\n"
        for _, row in open_trades.iterrows():
            t_id = int(row["trade_id"])
            t_asset = row["asset"]
            t_dir = row["direction"]
            t_entry = float(row["entry_price"])
            t_sl = float(row["stop_loss"]) if str(row["stop_loss"]).strip() != "" else 0.0
            t_tp = float(row["take_profit"]) if str(row["take_profit"]).strip() != "" else 0.0

            cur_price = latest_data.get(t_asset, {}).get("price", t_entry)
            unreal_pts = (cur_price - t_entry) if t_dir == "BUY" else (t_entry - cur_price)

            status_text += (
                f"• *Trade #{t_id}: {t_asset} ({t_dir})* @ `{t_entry:.2f}`\n"
                f"  Nu: `{cur_price:.2f}` (`{unreal_pts:+.2f} pts`) | SL: `{t_sl:.2f}` | TP: `{t_tp:.2f}`\n\n"
            )

    return status_text


# ==============================================================================
# 4. SCANNER MOTOR
# ==============================================================================
def scan_markets(sent_history: dict, is_manual_scan: bool = False) -> tuple[dict, dict]:
    now_utc = datetime.now(timezone.utc).strftime("%H:%M:%S UTC")
    open_trades = get_open_trades()
    has_open_trade = not open_trades.empty

    print(f"\n[{now_utc}] Tjekker DAX 40, S&P 500 & US Tech 100 (QQQ) ({INTERVAL}) | Åbne trades: {len(open_trades)}...")

    latest_data = {}

    for name, ticker in WATCHLIST.items():
        try:
            df = yf.download(ticker, interval=INTERVAL, period="1mo", progress=False, auto_adjust=True)

            if df.empty and name == "DAX 40":
                df = yf.download("EXS1.DE", interval=INTERVAL, period="1mo", progress=False, auto_adjust=True)

            if df.empty:
                print(f"  [-] {name}: Venter på markedsdata fra børsen...")
                continue

            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(0)

            df = df[["Open", "High", "Low", "Close"]].dropna()

            rolling_mean = df["Close"].rolling(20).mean()
            rolling_std = df["Close"].rolling(20).std()
            df["z"] = (df["Close"] - rolling_mean) / rolling_std

            hl = df["High"] - df["Low"]
            hc = (df["High"] - df["Close"].shift(1)).abs()
            lc = (df["Low"] - df["Close"].shift(1)).abs()
            tr = pd.concat([hl, hc, lc], axis=1).max(axis=1)
            df["atr"] = tr.rolling(14).mean()

            last = df.iloc[-1]
            bar_timestamp = df.index[-1]
            price = float(last["Close"])
            z_score = float(last["z"])
            atr = float(last["atr"])

            bar_dt_utc = bar_timestamp.tz_convert(timezone.utc) if bar_timestamp.tzinfo else bar_timestamp.replace(tzinfo=timezone.utc)
            bar_age_minutes = (datetime.now(timezone.utc) - bar_dt_utc).total_seconds() / 60.0

            is_open = bar_age_minutes <= 45

            latest_data[name] = {
                "price": price,
                "z_score": z_score,
                "atr": atr,
                "bar_time": bar_dt_utc.strftime("%d-%b %H:%M UTC"),
                "is_open": is_open,
            }

            if not is_open:
                print(f"  --> {name:7s} | Seneste bar er fra {bar_dt_utc.strftime('%d-%b %H:%M UTC')} (Lukket)")
                continue

            print(f"  --> {name:7s} | Kurs: {price:9.2f} | Z-Score: {z_score:+5.2f} | ATR: {atr:6.2f}")

            if has_open_trade:
                print(f"      [Pause] Har åben trade i logbogen - springer auto-alarm over.")
                continue

            signal_key = f"{name}_{bar_timestamp}"
            if signal_key in sent_history:
                continue

            if "DAX" in name:
                short_tag = "dax"
            elif "Tech" in name or "QQQ" in name:
                short_tag = "qqq"
            else:
                short_tag = "sp500"

            if z_score <= -Z_THRESHOLD:
                sl = price - 1.5 * atr
                tp = price + 1.5 * atr
                msg = (
                    f"🟢 *KØB SIGNAL (Mean Reversion)*\n\n"
                    f"📈 *Aktiv:* {name} ({INTERVAL})\n"
                    f"🎯 *Entry:* {price:.2f}\n"
                    f"🛑 *Stop-Loss:* {sl:.2f} (1.5 x ATR)\n"
                    f"💰 *Take-Profit:* {tp:.2f}\n"
                    f"📊 *Z-Score:* {z_score:+.2f} (Oversolgt)\n"
                    f"⏱ *Bar:* {bar_timestamp}\n\n"
                    f"📝 _Log hurtigt hvis du tager den:_\n"
                    f"`/open {short_tag} buy {price:.2f} Fulgte signal`"
                )
                print(f"  [+] SIGNAL: Sender KØB for {name} til Telegram!")
                send_telegram(msg)
                sent_history[signal_key] = True

            elif z_score >= Z_THRESHOLD:
                sl = price + 1.5 * atr
                tp = price - 1.5 * atr
                msg = (
                    f"🔴 *SÆLG SIGNAL (Mean Reversion)*\n\n"
                    f"📉 *Aktiv:* {name} ({INTERVAL})\n"
                    f"🎯 *Entry:* {price:.2f}\n"
                    f"🛑 *Stop-Loss:* {sl:.2f} (1.5 x ATR)\n"
                    f"💰 *Take-Profit:* {tp:.2f}\n"
                    f"📊 *Z-Score:* {z_score:+.2f} (Overkøbt)\n"
                    f"⏱ *Bar:* {bar_timestamp}\n\n"
                    f"📝 _Log hurtigt hvis du tager den:_\n"
                    f"`/open {short_tag} sell {price:.2f} Fulgte signal`"
                )
                print(f"  [+] SIGNAL: Sender SÆLG for {name} til Telegram!")
                send_telegram(msg)
                sent_history[signal_key] = True

        except Exception as e:
            print(f"  [!] Fejl ved scanning af {name}: {e}")

    if is_manual_scan:
        report = format_status_message(latest_data, title="✅ *Scanning fuldført! Her er de nyeste tal:*")
        send_telegram(report)

    return sent_history, latest_data


# ==============================================================================
# 5. HOVEDLOOP MED TELEGRAM KOMMANDOER
# ==============================================================================
def handle_incoming_messages(updates: list, latest_data: dict) -> bool:
    force_scan = False
    for update in updates:
        msg = update.get("message", {})
        raw_text = msg.get("text", "").strip()
        lower_text = raw_text.lower()
        sender_id = str(msg.get("chat", {}).get("id", ""))

        if sender_id != TELEGRAM_CHAT_ID or not raw_text:
            continue

        if lower_text in ["/status", "status", "/ping", "ping"]:
            status_text = format_status_message(latest_data)
            status_text += "💡 `Kommandoer: /scan | /open | /close | /note | /stats | /journal`"
            send_telegram(status_text)
            print("--> Besvarede /status kommando på Telegram.")

        elif lower_text in ["/scan", "scan"]:
            send_telegram("🔍 *Henter friske markedsdata for DAX 40, S&P 500 og US Tech 100 (QQQ)...*")
            print("--> Modtog /scan fra Telegram.")
            force_scan = True

        elif lower_text.startswith("/open") or lower_text.startswith("open "):
            reply = log_open_trade(raw_text, latest_data)
            send_telegram(reply)
            print("--> Loggede åben trade i trading_journal.csv (Auto-signaler sat på pause)")

        elif lower_text.startswith("/close") or lower_text.startswith("close "):
            reply = log_close_trade(raw_text)
            send_telegram(reply)
            print("--> Lukkede trade i trading_journal.csv")

        elif lower_text.startswith("/note") or lower_text.startswith("note "):
            reply = add_trade_note(raw_text)
            send_telegram(reply)
            print("--> Tilføjede refleksionsnote i trading_journal.csv")

        elif lower_text in ["/stats", "stats"]:
            send_telegram(get_journal_stats())
            print("--> Sendte /stats til Telegram.")

        elif lower_text in ["/journal", "journal", "/log", "log"]:
            send_telegram(get_recent_journal())
            print("--> Sendte /journal til Telegram.")

        elif lower_text in ["/help", "help", "hjælp", "/hjælp"]:
            help_msg = (
                "📖 *Kommandoer til din Quant Bot & Logbog:*\n\n"
                "• `/status` – Se om alt kører + aktuelle Z-scores & åbne trades\n"
                "• `/scan` – Hent friske markedsdata (kurs, Z-score & ATR) nu\n"
                "• `/open dax sell 25972 [note]` – Åbn trade (sætter auto-alarmer på pause)\n"
                "• `/close 25890 [note]` – Luk trade, udregn P&L og genaktiver auto-alarmer\n"
                "• `/note [id] <tekst>` – Tilføj en ekstra refleksion til seneste eller valgt trade\n"
                "• `/stats` – Se din Win Rate, gns. R-afkast og samlet P&L\n"
                "• `/journal` – Se dine seneste 5 trades"
            )
            send_telegram(help_msg)

    return force_scan


if __name__ == "__main__":
    load_journal()

    startup_msg = (
        "🚀 *Live Scanner & Trading Journal er startet!*\n\n"
        "Overvåger: *DAX 40*, *S&P 500* & *US Tech 100 (QQQ)* (15m)\n\n"
        "💬 *Kommandoer her i chatten:*\n"
        "• `/status` – Tjek markedsdata & åbne positioner\n"
        "• `/scan` – Hent friske tal (Z-score & ATR) nu\n"
        "• `/open dax sell 25972 [note]` – Åbn trade (pauser alarmer)\n"
        "• `/close 25890 [note]` – Luk trade (genaktiverer alarmer)\n"
        "• `/note [id] <tekst>` – Tilføj ekstra refleksion til en trade\n"
        "• `/stats` – Se din Win Rate & EV\n"
        "• `/journal` – Se dine seneste 5 trades"
    )
    send_telegram(startup_msg)
    print("=" * 65)
    print("LIVE SCANNER & TRADING JOURNAL KØRER")
    print(f"CSV Logbog: {JOURNAL_FILE}")
    print("Tryk Ctrl + C for at stoppe scanneren.")
    print("=" * 65)

    sent_cache = {}
    latest_market_data = {}
    last_scan_time = 0
    telegram_offset = 0

    sent_cache, latest_market_data = scan_markets(sent_cache)
    last_scan_time = time.time()

    try:
        while True:
            updates, telegram_offset = get_telegram_updates(telegram_offset)
            force_scan = handle_incoming_messages(updates, latest_market_data)

            current_time = time.time()
            if force_scan or (current_time - last_scan_time >= SCAN_DELAY_SECONDS):
                sent_cache, latest_market_data = scan_markets(sent_cache, is_manual_scan=force_scan)
                last_scan_time = current_time

            time.sleep(2)

    except KeyboardInterrupt:
        print("\nScanner stoppet af brugeren.")
