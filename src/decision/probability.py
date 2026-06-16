"""
v0.10: BTC 5min Up/Down 概率估算

用对数收益正态近似推算 P(BTC_end > PTB)：
  r = ln(btc_now / ptb)
  σ_t = σ_5m × sqrt(remaining / 300)
  P(up) = Φ(r / σ_t)

替换原 `edge = abs(change) * 20` 的魔法数公式。
"""

import math
from statistics import NormalDist


def implied_up_probability(
    btc_now: float,
    price_to_beat: float,
    seconds_remaining: float,
    sigma_5m: float,
) -> float:
    """5min Up/Down 市场 BTC 收高于 PTB 的概率

    Args:
        btc_now: BTC 当前现货价
        price_to_beat: 该 5min 市场的 Price to Beat
        seconds_remaining: 距离结算还剩秒数（0~300）
        sigma_5m: BTC 在 5 分钟尺度上的对数收益标准差（如 0.0015 = 0.15%）

    Returns:
        Up 方向概率，0.0~1.0
    """
    if btc_now <= 0 or price_to_beat <= 0:
        return 0.5
    if seconds_remaining <= 0:
        return 1.0 if btc_now > price_to_beat else 0.0
    r = math.log(btc_now / price_to_beat)
    sigma_remaining = sigma_5m * math.sqrt(max(seconds_remaining, 1) / 300.0)
    if sigma_remaining <= 0:
        return 1.0 if r > 0 else 0.0
    z = r / sigma_remaining
    return NormalDist().cdf(z)


def estimate_sigma_5m_from_15m(klines_15m: list[dict], lookback: int = 20) -> float:
    """从最近 N 根 15min K线估算 5min 对数收益标准差

    用 15m close-to-close log-return 标准差，再除 sqrt(3) 缩放到 5min 尺度。
    没有 1min K 线时的退化方案。
    """
    if not klines_15m or len(klines_15m) < 5:
        return 0.0015  # 默认 0.15%（BTC 5min 历史中位数）

    recent = klines_15m[-lookback:]
    closes = [float(k["close"]) for k in recent if k.get("close")]
    if len(closes) < 5:
        return 0.0015

    log_returns = []
    for i in range(1, len(closes)):
        if closes[i - 1] > 0 and closes[i] > 0:
            log_returns.append(math.log(closes[i] / closes[i - 1]))

    if len(log_returns) < 4:
        return 0.0015

    mean = sum(log_returns) / len(log_returns)
    var = sum((x - mean) ** 2 for x in log_returns) / max(len(log_returns) - 1, 1)
    sigma_15m = math.sqrt(var)
    sigma_5m = sigma_15m / math.sqrt(3)
    # 限制在合理范围内：0.05% ~ 1%
    return max(0.0005, min(0.01, sigma_5m))


def edge_for_direction(
    direction: str,
    btc_now: float,
    price_to_beat: float,
    seconds_remaining: float,
    sigma_5m: float,
    market_price: float,
) -> tuple[float, float]:
    """计算指定方向的真实 edge

    Returns:
        (probability, edge)  edge = prob - market_price
    """
    p_up = implied_up_probability(btc_now, price_to_beat, seconds_remaining, sigma_5m)
    if direction == "up":
        prob = p_up
    else:
        prob = 1.0 - p_up
    edge = prob - market_price
    return prob, edge
