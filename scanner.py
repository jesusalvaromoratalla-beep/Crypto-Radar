
import os
import json
import time
import requests
from datetime import datetime, timezone

BINANCE = "https://data-api.binance.vision"
BITGET = "https://api.bitget.com"

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

MIN_SCORE = 85
STATE_FILE = "seen_signals.json"
HOUR_MS = 60 * 60 * 1000

session = requests.Session()
session.headers["User-Agent"] = "CryptoRadar/2.0"


def get_data(url, params=None):
    response = session.get(url, params=params, timeout=12)
    response.raise_for_status()
    return response.json()


def get_bitget_data(endpoint, params):
    data = get_data(f"{BITGET}{endpoint}", params)

    if data.get("code") != "00000":
        raise ValueError(
            f"Bitget API: {data.get('code')} - {data.get('msg')}"
        )

    return data.get("data", [])


def calculate_rsi(prices, period=14):
    changes = [
        prices[i] - prices[i - 1]
        for i in range(1, len(prices))
    ]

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

    response = session.post(
        url,
        json={
            "chat_id": CHAT_ID,
            "text": message
        },
        timeout=20
    )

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


def get_binance_symbols():
    exchange = get_data(
        f"{BINANCE}/api/v3/exchangeInfo"
    )

    return [
        item["symbol"]
        for item in exchange["symbols"]
        if item["status"] == "TRADING"
        and item["quoteAsset"] == "USDT"
        and item.get("isSpotTradingAllowed", True)
    ]


def get_bitget_symbols():
    instruments = get_bitget_data(
        "/api/v3/market/instruments",
        {"category": "SPOT"}
    )

    return [
        item["symbol"]
        for item in instruments
        if item.get("category") == "SPOT"
        and item.get("quoteCoin") == "USDT"
        and item.get("status") == "online"
    ]


def get_binance_candles(symbol):
    candles = get_data(
        f"{BINANCE}/api/v3/klines",
        {
            "symbol": symbol,
            "interval": "1h",
            "limit": 80
        }
    )

    return candles


def get_bitget_candles(symbol):
    candles = get_bitget_data(
        "/api/v3/market/candles",
        {
            "category": "SPOT",
            "symbol": symbol,
            "interval": "1H",
            "limit": "80"
        }
    )

    return candles


def analyze(exchange, symbol):
    if exchange == "BINANCE":
        raw_candles = get_binance_candles(symbol)
    else:
        raw_candles = get_bitget_candles(symbol)

    # Ordenar las velas cronológicamente.
    raw_candles.sort(key=lambda c: int(c[0]))

    # Excluir cualquier vela que siga formándose.
    now_ms = int(time.time() * 1000)

    candles = [
        c for c in raw_candles
        if int(c[0]) + HOUR_MS <= now_ms
    ]

    if len(candles) < 55:
        return None

    prices = [float(c[4]) for c in candles]
    volumes = [float(c[5]) for c in candles]

    price = prices[-1]
    rsi = calculate_rsi(prices)
    ema20 = ema(prices, 20)
    ema50 = ema(prices, 50)

    average_volume = sum(volumes[-21:-1]) / 20

    volume_ratio = (
        volumes[-1] / average_volume
        if average_volume else 0
    )

    previous_high = max(
        float(c[2]) for c in candles[-21:-1]
    )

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
        reasons.append(
            f"Volumen: {volume_ratio:.1f}x la media"
        )

    if price > previous_high:
        score += 25
        reasons.append("Ruptura de resistencia reciente")

    # Detector orientativo de posible acumulación.
    recent_prices = prices[-12:]

    range_pct = (
        (max(recent_prices) - min(recent_prices))
        / price * 100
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

    if accumulation:
        reasons.append("Posible acumulación detectada")

    return {
        "exchange": exchange,
        "symbol": symbol,
        "price": price,
        "rsi": rsi,
        "volume": volume_ratio,
        "score": score,
        "reasons": reasons,
        "accumulation": accumulation,
        "candle": int(candles[-1][0])
    }


def scan_exchange(exchange, symbols, history):
    print(
        f"{exchange}: monedas que se van a analizar: "
        f"{len(symbols)}"
    )

    sent = 0

    for index, symbol in enumerate(symbols, start=1):
        try:
            time.sleep(0.1)

            result = analyze(exchange, symbol)

            if not result or result["score"] < MIN_SCORE:
                continue

            key = (
                f'{exchange}:{symbol}:{result["candle"]}'
            )

            if key in history:
                continue

            reasons = "\n".join(
                "• " + reason
                for reason in result["reasons"]
            )

            accumulation_label = (
                "🟠 POSIBLE ACUMULACIÓN\n"
                if result["accumulation"]
                else ""
            )

            message = (
                "📡 CRYPTO RADAR INTELIGENTE\n"
                f"🏦 Exchange: {exchange}\n"
                "🟢 POSIBLE OPORTUNIDAD PARA VIGILAR\n\n"
                f"{accumulation_label}"
                f"🪙 {symbol}\n"
                f"💰 Precio: {result['price']:.10g} USDT\n"
                f"🎯 Puntuación: {result['score']}/100\n"
                f"📊 RSI: {result['rsi']:.1f}\n"
                f"📈 Volumen: {result['volume']:.2f}x\n\n"
                f"Señales detectadas:\n{reasons}\n\n"
                "⚠️ Señal técnica, no es una predicción "
                "ni una orden de compra."
            )

            send_alert(message)

            history[key] = datetime.now(
                timezone.utc
            ).isoformat()

            sent += 1
            print(
                f"Alerta enviada: {exchange} {symbol} "
                f"({result['score']})"
            )

            time.sleep(0.5)

        except requests.RequestException as error:
            print(
                f"Error de conexión: {exchange} "
                f"{symbol}: {error}"
            )

        except (ValueError, KeyError, TypeError, IndexError) as error:
            print(
                f"Error de datos: {exchange} "
                f"{symbol}: {error}"
            )

        if index % 100 == 0:
            print(
                f"{exchange}: progreso "
                f"{index}/{len(symbols)}"
            )

    print(f"{exchange}: alertas enviadas: {sent}")


def main():
    print(
        "CRYPTO RADAR INTELIGENTE iniciado:",
        datetime.now(timezone.utc)
    )

    history = load_history()

    # Binance
    try:
        binance_symbols = get_binance_symbols()
        scan_exchange(
            "BINANCE",
            binance_symbols,
            history
        )
    except (requests.RequestException, ValueError, KeyError) as error:
        print("Error general de Binance:", error)

    # Bitget
    try:
        bitget_symbols = get_bitget_symbols()
        scan_exchange(
            "BITGET",
            bitget_symbols,
            history
        )
    except (requests.RequestException, ValueError, KeyError) as error:
        print("Error general de Bitget:", error)

    # Limitar el tamaño del historial.
    if len(history) > 2000:
        history = dict(list(history.items())[-1000:])

    save_history(history)

    print("Análisis de Binance y Bitget terminado.")


if __name__ == "__main__":
    main()
