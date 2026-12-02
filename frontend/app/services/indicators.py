from math import sqrt


def calculate_latest_rsi(closes: list[float], period: int = 14) -> float | None:
    """Compute TradingView/StockAnalysis-compatible Wilder RMA RSI for the latest close."""
    length = len(closes)
    if length <= period:
        return None
    first_changes = [closes[pos] - closes[pos - 1] for pos in range(1, period + 1)]
    avg_gain = sum(max(value, 0.0) for value in first_changes) / period
    avg_loss = sum(max(-value, 0.0) for value in first_changes) / period
    for index in range(period + 1, length):
        delta = closes[index] - closes[index - 1]
        gain = max(delta, 0.0)
        loss = max(-delta, 0.0)
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
    if avg_loss == 0:
        return 50.0 if avg_gain == 0 else 100.0
    if avg_gain == 0:
        return 0.0
    return round(100.0 - 100.0 / (1.0 + avg_gain / avg_loss), 2)


def calculate_indicators(closes: list[float]) -> dict:
    length = len(closes)

    def moving_average(period: int) -> list[float | None]:
        values: list[float | None] = [None] * length
        for index in range(period - 1, length):
            values[index] = round(sum(closes[index - period + 1:index + 1]) / period, 4)
        return values

    rsi: list[float | None] = [None] * length
    if length > 14:
        first_changes = [closes[pos] - closes[pos - 1] for pos in range(1, 15)]
        avg_gain = sum(max(value, 0.0) for value in first_changes) / 14
        avg_loss = sum(max(-value, 0.0) for value in first_changes) / 14
        if avg_loss == 0:
            rsi[14] = 50.0 if avg_gain == 0 else 100.0
        elif avg_gain == 0:
            rsi[14] = 0.0
        else:
            rsi[14] = round(100.0 - 100.0 / (1.0 + avg_gain / avg_loss), 2)
        for index in range(15, length):
            delta = closes[index] - closes[index - 1]
            gain = max(delta, 0.0)
            loss = max(-delta, 0.0)
            avg_gain = (avg_gain * 13 + gain) / 14
            avg_loss = (avg_loss * 13 + loss) / 14
            if avg_loss == 0:
                rsi[index] = 50.0 if avg_gain == 0 else 100.0
            elif avg_gain == 0:
                rsi[index] = 0.0
            else:
                rsi[index] = round(100.0 - 100.0 / (1.0 + avg_gain / avg_loss), 2)

    def ema(period: int) -> list[float | None]:
        values: list[float | None] = [None] * length
        if length < period:
            return values
        current = sum(closes[:period]) / period
        values[period - 1] = round(current, 4)
        multiplier = 2 / (period + 1)
        for index in range(period, length):
            current = closes[index] * multiplier + current * (1 - multiplier)
            values[index] = round(current, 4)
        return values

    sma20 = moving_average(20)
    sma50 = moving_average(50)
    upper: list[float] = []
    lower: list[float] = []
    for index in range(length):
        window = closes[max(0, index - 19):index + 1]
        mean = sum(window) / len(window)
        deviation = sqrt(sum((value - mean) ** 2 for value in window) / len(window))
        upper.append(round(mean + 2 * deviation, 4))
        lower.append(round(mean - 2 * deviation, 4))

    fast = ema(12)
    slow = ema(26)
    macd: list[float | None] = [round(a - b, 4) if a is not None and b is not None else None for a, b in zip(fast, slow)]
    signal_values = [value if value is not None else 0 for value in macd]
    signal: list[float | None] = [None] * length
    if length >= 9:
        current = sum(signal_values[:9]) / 9
        signal[8] = round(current, 4)
        multiplier = 2 / 10
        for index in range(9, length):
            current = signal_values[index] * multiplier + current * (1 - multiplier)
            signal[index] = round(current, 4)

    return {
        "rsi": rsi,
        "sma20": sma20,
        "sma50": sma50,
        "bollinger": {"upper": upper, "lower": lower},
        "macd": macd,
        "macd_signal": signal,
        "latest_rsi": next((value for value in reversed(rsi) if value is not None), None),
        "latest_sma20": next((value for value in reversed(sma20) if value is not None), None),
    }
