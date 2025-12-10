import os
import json
import time
from datetime import datetime
import sys
import requests
import math

API_URL = "https://api.binance.com"

# Dossier snapshots sur le BUREAU
HOME = os.path.expanduser("~")
SNAPSHOT_DIR = os.path.join(HOME, "Desktop", "crypto_snaps")

session = requests.Session()

# -------------------------------------------------------
#  INDICATEURS TECHNIQUES
# -------------------------------------------------------

def ema(values, period):
    if not values or len(values) < period:
        return None
    ema_val = sum(values[:period]) / period
    k = 2 / (period + 1)
    for price in values[period:]:
        ema_val = price * k + ema_val * (1 - k)
    return ema_val


def rsi(values, period=14):
    if not values or len(values) < period + 1:
        return None

    gains = []
    losses = []
    for i in range(1, len(values)):
        change = values[i] - values[i - 1]
        if change >= 0:
            gains.append(change)
            losses.append(0.0)
        else:
            gains.append(0.0)
            losses.append(-change)

    if len(gains) < period:
        return None

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period

    if avg_loss == 0:
        return 100.0

    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


def atr(highs, lows, closes, period=14):
    if not highs or len(highs) < period + 1:
        return None

    trs = []
    for i in range(1, len(highs)):
        high = highs[i]
        low = lows[i]
        prev_close = closes[i - 1]
        tr = max(
            high - low,
            abs(high - prev_close),
            abs(low - prev_close),
        )
        trs.append(tr)

    if len(trs) < period:
        return None

    atr_val = sum(trs[:period]) / period
    for tr in trs[period:]:
        atr_val = (atr_val * (period - 1) + tr) / period
    return atr_val


def vwap(highs, lows, closes, volumes, length=None):
    n = len(closes)
    if n == 0:
        return None
    if length is None or length > n:
        length = n

    sum_pv = 0.0
    sum_v = 0.0
    for i in range(n - length, n):
        typical = (highs[i] + lows[i] + closes[i]) / 3
        vol = volumes[i]
        sum_pv += typical * vol
        sum_v += vol

    if sum_v == 0:
        return None
    return sum_pv / sum_v


def detect_breakout(highs, lows, closes, lookback=10):
    """
    Breakout simple sur 5m :
    - "up" si close > plus haut des X bougies précédentes
    - "down" si close < plus bas des X bougies précédentes
    - "none" sinon
    """
    n = len(closes)
    if n < lookback + 1:
        return "none"

    recent_high = max(highs[n - lookback - 1 : n - 1])
    recent_low = min(lows[n - lookback - 1 : n - 1])
    last_close = closes[-1]

    if last_close > recent_high:
        return "up"
    if last_close < recent_low:
        return "down"
    return "none"


def classify_trend(ema9, ema21, tol=1e-6):
    """
    Renvoie 'up', 'down', 'flat' ou 'unknown'
    selon la position de EMA9 vs EMA21.
    """
    if ema9 is None or ema21 is None:
        return "unknown"
    if ema9 > ema21 * (1 + tol):
        return "up"
    if ema9 < ema21 * (1 - tol):
        return "down"
    return "flat"


# -------------------------------------------------------
#  DATA BINANCE
# -------------------------------------------------------

def get_klines(symbol, interval, limit=100):
    url = f"{API_URL}/api/v3/klines"
    resp = session.get(
        url,
        params={"symbol": symbol, "interval": interval, "limit": limit},
        timeout=10,
    )
    resp.raise_for_status()
    return resp.json()


def get_top_usdc_symbols(top_n=50):
    """
    Récupère toutes les paires et renvoie le TOP N USDC par volume 24h.
    """
    url = f"{API_URL}/api/v3/ticker/24hr"
    resp = session.get(url, timeout=15)
    resp.raise_for_status()
    data = resp.json()

    pairs = []
    for t in data:
        sym = t.get("symbol")
        if not sym or not sym.endswith("USDC"):
            continue
        try:
            qv = float(t.get("quoteVolume", "0"))
        except Exception:
            qv = 0.0
        pairs.append((sym, qv))

    if not pairs:
        print("[WARN] Aucune paire USDC trouvée.")
        return []

    pairs.sort(key=lambda x: x[1], reverse=True)
    symbols = [s for s, _ in pairs[:top_n]]
    print(f"[INFO] Top {top_n} paires USDC par volume 24h : {len(symbols)} retenues.")
    return symbols


# -------------------------------------------------------
#  SNAPSHOTS (SUR LE BUREAU)
# -------------------------------------------------------

def ensure_snapshot_dir():
    """
    Assure que SNAPSHOT_DIR est un dossier (sur le Bureau).
    Si un fichier existe avec ce nom, on le renomme.
    """
    if os.path.exists(SNAPSHOT_DIR) and not os.path.isdir(SNAPSHOT_DIR):
        backup = SNAPSHOT_DIR + "_backup_" + datetime.now().strftime("%Y%m%d_%H%M%S")
        os.rename(SNAPSHOT_DIR, backup)
        print(f"[WARN] Fichier '{SNAPSHOT_DIR}' renommé en '{backup}'.")
    os.makedirs(SNAPSHOT_DIR, exist_ok=True)


def save_snapshot(results):
    ensure_snapshot_dir()
    ts = datetime.now().strftime("%Y-%m-%d_%H-%M")
    path = os.path.join(SNAPSHOT_DIR, f"{ts}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=4)
    print(f"[INFO] Snapshot créé : {path} ({len(results)} paires)")
    return path


# -------------------------------------------------------
#  ANALYSE D'UNE PAIRE (PACK COMPLET + SCORING)
# -------------------------------------------------------

def analyze_pair(symbol):
    """
    Récupère 100 bougies 1m et 5m et calcule :
      - var 1m / 5m / 15m / 1h
      - vol 1m / 5m
      - RSI 1m / 5m
      - EMA9 / EMA21 en 1m & 5m
      - VWAP 1m / 5m
      - ATR 5m + ATR en %
      - Breakout 5m
      - Trend 1m / 5m
      - Volume ratio 1m (spike)
      - Score global
      - Label de setup (LONG / NO_TRADE)
    """
    c1 = get_klines(symbol, "1m", 100)
    c5 = get_klines(symbol, "5m", 100)

    if not c1:
        raise ValueError(f"Aucune donnée 1m pour {symbol}")

    closes_1m = [float(c[4]) for c in c1]
    highs_1m = [float(c[2]) for c in c1]
    lows_1m = [float(c[3]) for c in c1]
    vols_1m = [float(c[5]) for c in c1]

    closes_5m = [float(c[4]) for c in c5] if c5 else []
    highs_5m = [float(c[2]) for c in c5] if c5 else []
    lows_5m = [float(c[3]) for c in c5] if c5 else []
    vols_5m = [float(c[5]) for c in c5] if c5 else []

    price = closes_1m[-1]

    def var(values, n):
        if len(values) < n + 1:
            return 0.0
        start = values[-n - 1]
        end = values[-1]
        if start == 0:
            return 0.0
        return (end - start) / start * 100

    var_1m = var(closes_1m, 1)
    var_5m = var(closes_1m, 5)
    var_15m = var(closes_1m, 15)
    var_1h = var(closes_1m, 60)

    rsi_1m = rsi(closes_1m, 14)
    rsi_5m = rsi(closes_5m, 14) if closes_5m else None

    ema9_1m = ema(closes_1m, 9)
    ema21_1m = ema(closes_1m, 21)
    ema9_5m = ema(closes_5m, 9) if closes_5m else None
    ema21_5m = ema(closes_5m, 21) if closes_5m else None

    vwap_1m = vwap(highs_1m, lows_1m, closes_1m, vols_1m, length=20)
    vwap_5m = vwap(highs_5m, lows_5m, closes_5m, vols_5m, length=20) if closes_5m else None

    atr_5m = atr(highs_5m, lows_5m, closes_5m, period=14) if closes_5m else None
    atr_perc = (atr_5m / price * 100) if (atr_5m is not None and price > 0) else None

    breakout_5m = (
        detect_breakout(highs_5m, lows_5m, closes_5m, lookback=10)
        if closes_5m
        else "none"
    )

    trend_1m = classify_trend(ema9_1m, ema21_1m)
    trend_5m = classify_trend(ema9_5m, ema21_5m) if closes_5m else "unknown"

    volume_ratio_1m = None
    if len(vols_1m) >= 6:
        avg_vol = sum(vols_1m[-6:-1]) / 5
        if avg_vol > 0:
            volume_ratio_1m = vols_1m[-1] / avg_vol

    # ---------------------------------------------------
    # SCORING (pondéré pour le scalp)
    # ---------------------------------------------------
    score = 0.0

    # Momentum 5m
    if var_5m > 0.3:
        score += min(var_5m / 0.5, 2.0)
    # micro impulsion actuelle
    if var_1m > 0:
        score += 0.5

    # RSI sweet spot
    if rsi_1m is not None:
        if 50 <= rsi_1m <= 70:
            score += 1.0
        elif 45 <= rsi_1m < 50 or 70 < rsi_1m <= 75:
            score += 0.5

    if rsi_5m is not None:
        if 50 <= rsi_5m <= 70:
            score += 1.0
        elif 45 <= rsi_5m < 50 or 70 < rsi_5m <= 75:
            score += 0.5

    # Breakout
    if breakout_5m == "up":
        score += 1.0
    elif breakout_5m == "down":
        score -= 0.5

    # Trend EMA
    if trend_1m == "up":
        score += 0.5
    elif trend_1m == "down":
        score -= 0.5

    if trend_5m == "up":
        score += 0.5
    elif trend_5m == "down":
        score -= 0.5

    # Volume spike 1m
    if volume_ratio_1m is not None:
        if volume_ratio_1m > 2.5:
            score += 1.0
        elif volume_ratio_1m > 1.5:
            score += 0.5

    # Volatilité exploitable
    if atr_perc is not None:
        if 0.2 <= atr_perc <= 5.0:
            score += 0.5
        if 0.5 <= atr_perc <= 10.0:
            score += 0.5

    # ---------------------------------------------------
    # CLASSIFICATION DU SETUP (pensé pour LONG en spot)
    # ---------------------------------------------------
    setup = "NO_TRADE"
    if (
        var_5m > 0
        and rsi_1m is not None
        and 45 <= rsi_1m <= 75
        and (rsi_5m is None or 45 <= rsi_5m <= 75)
        and trend_1m == "up"
        and (volume_ratio_1m is None or volume_ratio_1m >= 1.2)
    ):
        if breakout_5m in ("up", "none"):
            setup = "LONG"

    return {
        "symbol": symbol,
        "price": price,
        "var_1m": var_1m,
        "var_5m": var_5m,
        "var_15m": var_15m,
        "var_1h": var_1h,
        "vol_1m": vols_1m[-1],
        "vol_5m": vols_5m[-1] if vols_5m else 0.0,
        "rsi_1m": rsi_1m,
        "rsi_5m": rsi_5m,
        "ema9_1m": ema9_1m,
        "ema21_1m": ema21_1m,
        "ema9_5m": ema9_5m,
        "ema21_5m": ema21_5m,
        "vwap_1m": vwap_1m,
        "vwap_5m": vwap_5m,
        "atr_5m": atr_5m,
        "atr_perc": atr_perc,
        "breakout_5m": breakout_5m,
        "trend_1m": trend_1m,
        "trend_5m": trend_5m,
        "volume_ratio_1m": volume_ratio_1m,
        "score": score,
        "setup": setup,
    }


# -------------------------------------------------------
#  MAIN
# -------------------------------------------------------

def main():
    # TOP N par défaut : 50 (pack complet = plus lourd)
    top_n = 50
    if len(sys.argv) >= 2:
        try:
            top_n = int(sys.argv[1])
        except ValueError:
            print("[WARN] Argument top_n invalide, utilisation de 50.")

    print(f"[INFO] Scan USDC pack complet – TOP_N = {top_n}")

    try:
        symbols = get_top_usdc_symbols(top_n=top_n)
    except Exception as e:
        print(f"[ERREUR] Impossible de récupérer les paires USDC : {e}")
        return

    if not symbols:
        print("[WARN] Aucune paire USDC à analyser.")
        save_snapshot([])
        return

    results = []
    total = len(symbols)

    for idx, sym in enumerate(symbols, start=1):
        print(f"[SCAN] {idx}/{total} - {sym}")
        try:
            info = analyze_pair(sym)
            results.append(info)
        except Exception as e:
            print(f"[WARN] Échec analyse {sym} : {e}")
        time.sleep(0.05)  # un peu de marge, pack complet

    snapshot_path = save_snapshot(results)

    # Résumé console rapide : TOP 10 par score
    if results:
        sorted_by_score = sorted(results, key=lambda x: x.get("score", 0.0), reverse=True)
        print("\n[TOP 10] Meilleurs scores (setup scalp/intraday) :")
        for row in sorted_by_score[:10]:
            rsi1 = row.get("rsi_1m")
            rsi1_str = f"{rsi1:.1f}" if isinstance(rsi1, (int, float)) else "NA"
            print(
                f"  {row['symbol']:<10} "
                f"score={row['score']:.2f}  "
                f"rsi_1m={rsi1_str}  "
                f"var_5m={row['var_5m']:+5.2f}%  "
                f"setup={row.get('setup','')}"
            )
    else:
        print("\n[WARN] Aucun résultat exploitable.")

    print("\n[INFO] Snapshot prêt pour analyse :")
    print(f"       {snapshot_path}")


if __name__ == "__main__":
    main()
