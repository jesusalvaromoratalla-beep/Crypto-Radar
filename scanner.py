
import os
import json
import time
import requests
from datetime import datetime, timezone

BINANCE = "https://data-api.binance.vision"
TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

MIN_SCORE = 85
STATE_FILE = "seen_signals.json"

session = requests.Session()
session.headers["User-Agent"] = "CryptoRadar/1.0"


def get_data(url, params=None):
    response = session.get(url, params=params, timeout=20)
    response.raise_for_status()
    return response.json()


def calculate_rsi(prices, period=14):
    changes = [prices[i] - prices[i-1]
               for i in range(1, len(prices))]
    gains = [max(x, 0) for x in changes]
    losses = [max(-x, 0) for x in changes]

    avg_gain = sum(gains[-period:]) / period
    avg_loss = sum(losses[-period:]) / period

    if avg_loss == 0:
        return 100

    return 100 - (100 / (1 + avg_gain / avg_loss))


def ema(values, period):
    result = sum(values[:period]) / period
    multiplier = 2 / (period + 1)

    for value in values[period:]:
        result = value * multiplier + result * (1 - multiplier)

    return result


def send_alert(message):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"

    response = session.post(url, json={
        "chat_id": CHAT_ID,
        "text": message
    }, timeout=20)

    response.raise_for_status()


def load_history():
    try:
        with open(STATE_FILE, "r") as file:
            return json.load(file)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_history(history):
    with open(STATE_FILE, "w") as file:
        json.dump(history, file, indent=2)


def analyze(symbol):
    candles = get_data(
        f"{BINANCE}/api/v3/klines",
        {"symbol": symbol, "interval": "1h", "limit": 80}
    )

    # Excluir la vela que todavía está formándose.
    candles = candles[:-1]

    prices = [float(c[4]) for c in candles]
    volumes = [float(c[5]) for c in candles]

    if len(prices) < 55:
        return None

    price = prices[-1]
    rsi = calculate_rsi(prices)
    ema20 = ema(prices, 20)
    ema50 = ema(prices, 50)

    average_volume = sum(volumes[-21:-1]) / 20
    volume_ratio = (
        volumes[-1] / average_volume if average_volume else 0
    )

    previous_high = max(float(c[2]) for c in candles[-21:-1])

    score = 0
    reasons = []

    if 35 <= rsi <= 55:
        score += 20
        reasons.append(f"RSI en recuperación: {rsi:.1f}")

    if prices[-1] > prices[-2] > prices[-3]:
        score += 10
        reasons.append("Tres cierres ascendentes")

    if price > ema20:
        score += 10
        reasons.append("Precio sobre EMA20")

    if ema20 > ema50:
        score += 15
        reasons.append("EMA20 sobre EMA50")

    if volume_ratio >= 1.5:
        score += 20
        reasons.append(f"Volumen: {volume_ratio:.1f}x la media")

    if price > previous_high:
        score += 25
        reasons.append("Ruptura de resistencia reciente")

    
    # Detector orientativo de posible acumulación
    recent_prices = prices[-12:]
    range_pct = (
        (max(recent_prices) - min(recent_prices)) / price * 100
        if price else 999
    )

    recent_volume = sum(volumes[-3:]) / 3
    baseline_volume = sum(volumes[-20:-3]) / 17

    green_candles = sum(
        1 for c in candles[-5:]
        if float(c[4]) > float(c[1])
    )

    price_change = (
        (prices[-1] / prices[-6] - 1) * 100
        if prices[-6] else 0
    )

    accumulation = (
        range_pct <= 4
        and baseline_volume > 0
        and recent_volume >= baseline_volume * 1.2
        and green_candles >= 3
        and -1.5 <= price_change <= 3.5
    )

    return {
        "symbol": symbol,
        "price": price,
        "rsi": rsi,
        "volume": volume_ratio,
        "score": score,
        "reasons": reasons,
        "candle": int(candles[-1][0])
    }


def main():
    print("CRYPTO RADAR iniciado:", datetime.now(timezone.utc))

    history = load_history()

    exchange = get_data(f"{BINANCE}/api/v3/exchangeInfo")

    symbols_allowed = {
        item["symbol"]
        for item in exchange["symbols"]
        if item["status"] == "TRADING"
        and item["quoteAsset"] == "USDT"
        and item.get("isSpotTradingAllowed", True)
    }

    tickers = get_data(f"{BINANCE}/api/v3/ticker/24hr")

    candidates = [
    item for item in tickers
    if item["symbol"] in symbols_allowed
]

    symbols = [item["symbol"] for item in candidates]

    print("Monedas que se van a analizar:", len(symbols))

    for symbol in symbols:
        try:
            time.sleep(0.1)
            result = analyze(symbol)

            if not result or result["score"] < MIN_SCORE:
                continue

            key = f'{symbol}:{result["candle"]}'

            if key in history:
                continue

            reasons = "\n".join(
                "• " + reason for reason in result["reasons"]
            )

            message = (
                "📡 CRYPTO RADAR\n"
                "🟢 POSIBLE OPORTUNIDAD PARA VIGILAR\n\n"
                f"🪙 {symbol}\n"
                f"💰 Precio: {result['price']:.8f} USDT\n"
                f"🎯 Puntuación: {result['score']}/100\n"
                f"📊 RSI: {result['rsi']:.1f}\n"
                f"📈 Volumen: {result['volume']:.2f}x\n\n"
                f"Señales detectadas:\n{reasons}\n\n"
                "⚠️ No es una predicción ni una orden de compra. "
                "Comprueba los riesgos antes de operar."
            )

            send_alert(message)
            history[key] = datetime.now(timezone.utc).isoformat()

            print("Alerta enviada:", symbol)
            time.sleep(0.5)

        except requests.RequestException as error:
            print("Error de conexión:", symbol, error)
        except (ValueError, KeyError, TypeError) as error:
            print("Error de datos:", symbol, error)

    # Limitar el tamaño del historial.
    if len(history) > 1000:
        history = dict(list(history.items())[-500:])

    save_history(history)
    print("Análisis terminado.")


if __name__ == "__main__":
    main()
