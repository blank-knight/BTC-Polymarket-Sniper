"""
v0.10: 快速 PTB 获取器（不用 Playwright）

Polymarket BTC up/down 5m 市场的 Price-to-Beat = 该窗口开始时刻的 BTC 价。
结算源是 Chainlink BTC/USD data stream，但 Binance BTC/USDT 在该时刻的价格
与 Chainlink 几乎一致（< $5 偏差），可直接用作 PTB 估算。

层级回退：
  1. WS 实时成交流（recent_trades 队列）查询 start_ts 时刻的成交价 — <50ms
  2. Binance REST 拉 1m K线 open 价 — ~200ms
  3. （可选）老 Playwright fetcher 兜底 — 3-5s

之前的 PriceBeatFetcher 用 Playwright + 3s sleep，开盘后秒开窗口已经错过。
"""

import asyncio
from typing import Optional

from src.price.binance_rest import fetch_kline_open_at
from src.utils.logger import setup_logger

logger = setup_logger("fast_price_beat")


class FastPriceBeatFetcher:
    """快速 PTB 获取器

    Args:
        price_manager: PriceManager 实例（用于访问 WS trade 流）
        fallback_fetcher: 可选的 Playwright fetcher，前两层都失败时兜底
    """

    def __init__(self, price_manager, fallback_fetcher: Optional[object] = None):
        self.pm = price_manager
        self.fallback = fallback_fetcher
        self._fallback_started = False

    async def start(self) -> bool:
        """与旧接口兼容；本身不需要启动 — 不预启动 Playwright（按需）"""
        logger.info("⚡ FastPriceBeatFetcher 就绪（WS → REST，Playwright 按需兜底）")
        return True

    async def _ensure_fallback_started(self) -> bool:
        if self._fallback_started or not self.fallback:
            return self._fallback_started
        try:
            ok = await self.fallback.start()
            self._fallback_started = bool(ok)
            return self._fallback_started
        except Exception as e:
            logger.error(f"按需启动 Playwright 失败: {e}")
            return False

    async def fetch_price_to_beat(self, slug: str) -> Optional[float]:
        """从 slug 解析 start_ts，依次尝试三层数据源"""
        try:
            start_ts = int(slug.rsplit("-", 1)[-1])
        except (ValueError, IndexError):
            logger.warning(f"无法从 slug 解析时间戳: {slug}")
            return None

        # 1. WS 历史成交查询（最快，毫秒级）
        if self.pm and self.pm.ws:
            price = self.pm.ws.get_price_at_timestamp(start_ts, tolerance_sec=5)
            if price and price > 0:
                logger.info(f"⚡ PTB[WS]: ${price:,.2f} (slug start_ts={start_ts})")
                return price

        # 2. REST 1m kline open 价（百毫秒级）
        try:
            price = await fetch_kline_open_at(start_ts, interval="1m")
            if price and price > 0:
                logger.info(f"⚡ PTB[REST]: ${price:,.2f} (slug start_ts={start_ts})")
                return price
        except Exception as e:
            logger.warning(f"REST PTB 失败: {e}")

        # 3. Playwright 兜底（按需启动，秒级）
        if self.fallback:
            logger.warning("WS+REST 都失败，按需启动 Playwright 兜底")
            if await self._ensure_fallback_started():
                try:
                    return await self.fallback.fetch_price_to_beat(slug)
                except Exception as e:
                    logger.error(f"Playwright PTB 也失败: {e}")

        return None

    async def stop(self):
        if self._fallback_started and self.fallback and hasattr(self.fallback, "stop"):
            try:
                await self.fallback.stop()
            except Exception:
                pass
