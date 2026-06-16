"""
v0.10: 链上 fills 与 DB trades 对账

用法:
  python reconcile.py                 # 全量对账
  python reconcile.py --days 1        # 仅最近 1 天
  python reconcile.py --fix-bankroll  # 用对账后的真 PnL 校准 bankroll

为什么需要这个:
- DB 里 trades 表显示的 PnL 可能与钱包真实 PnL 严重偏离
- 原因：FOK 时代之前 GTC 单大量过期，fee 按 4% 错算，状态判断在 RPC 抖动时出错
- 对账后才知道实际亏多少
"""

import argparse
import os
from datetime import datetime, timezone, timedelta

from dotenv import load_dotenv
load_dotenv()

import requests
from src.utils.db import get_connection
from src.utils.logger import setup_logger

logger = setup_logger("reconcile")

DATA_API = "https://data-api.polymarket.com"


def fetch_onchain_trades(funder: str, since_ts: int | None = None) -> list[dict]:
    """从 Polymarket data-api 拉取该地址的所有链上成交"""
    all_trades = []
    offset = 0
    limit = 100

    while True:
        params = {"user": funder, "limit": limit, "offset": offset}
        try:
            r = requests.get(f"{DATA_API}/trades", params=params, timeout=15)
            if r.status_code != 200:
                logger.warning(f"data-api 返回 {r.status_code}: {r.text[:200]}")
                break
            page = r.json()
            if not page:
                break
            all_trades.extend(page)
            if len(page) < limit:
                break
            offset += limit
            # 时间过滤：拉到比 since_ts 早就停
            if since_ts:
                last_ts = int(page[-1].get("timestamp", 0))
                if last_ts < since_ts:
                    break
        except Exception as e:
            logger.error(f"拉取链上成交异常: {e}")
            break

    if since_ts:
        all_trades = [t for t in all_trades if int(t.get("timestamp", 0)) >= since_ts]
    return all_trades


def fetch_closed_positions(funder: str) -> list[dict]:
    """拉取已结算仓位（含 realizedPnl）"""
    try:
        r = requests.get(
            f"{DATA_API}/closed-positions",
            params={"user": funder, "limit": 500},
            timeout=15,
        )
        if r.status_code == 200:
            return r.json()
    except Exception as e:
        logger.error(f"拉取 closed-positions 失败: {e}")
    return []


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=30, help="对账天数（默认 30 天）")
    parser.add_argument("--fix-bankroll", action="store_true", help="用真 PnL 写回 pnl_log")
    args = parser.parse_args()

    funder = os.getenv("POLYMARKET_FUNDER", "")
    if not funder:
        logger.error("POLYMARKET_FUNDER 未设置")
        return

    since_dt = datetime.now(timezone.utc) - timedelta(days=args.days)
    since_ts = int(since_dt.timestamp())

    logger.info(f"📊 对账: {funder[:10]}... | 自 {since_dt.date()} 起")
    logger.info("=" * 60)

    # 1. 拉链上成交
    onchain = fetch_onchain_trades(funder, since_ts)
    logger.info(f"链上成交: {len(onchain)} 笔")

    # 2. 拉链上已结算仓位
    closed = fetch_closed_positions(funder)
    logger.info(f"已结算仓位: {len(closed)} 个")

    # 3. 计算链上真 PnL（从 closed-positions）
    real_pnl = 0.0
    real_wins = 0
    real_losses = 0
    btc_pnl = 0.0
    btc_wins = 0
    btc_losses = 0
    for p in closed:
        slug = (p.get("slug") or p.get("market") or "").lower()
        pnl = float(p.get("realizedPnl", p.get("pnl", 0)) or 0)
        real_pnl += pnl
        if pnl > 0:
            real_wins += 1
        elif pnl < 0:
            real_losses += 1
        if "btc-updown" in slug or ("btc" in slug and ("up" in slug or "down" in slug)):
            btc_pnl += pnl
            if pnl > 0:
                btc_wins += 1
            elif pnl < 0:
                btc_losses += 1

    # 4. 拉 DB trades（settled）
    conn = get_connection()
    rows = conn.execute(
        "SELECT * FROM trades WHERE settled_at IS NOT NULL ORDER BY settled_at DESC"
    ).fetchall()
    db_pnl = sum(r["pnl"] or 0 for r in rows)
    db_wins = sum(1 for r in rows if (r["pnl"] or 0) > 0)
    db_losses = sum(1 for r in rows if (r["pnl"] or 0) < 0)
    db_expired = sum(1 for r in rows if r["status"] == "expired")
    conn.close()

    # 5. 对比
    logger.info("")
    logger.info("───────── 链上真实（自钱包） ─────────")
    logger.info(f"全部市场 PnL: ${real_pnl:+.2f} (赢 {real_wins} / 输 {real_losses})")
    logger.info(f"BTC 5m  PnL: ${btc_pnl:+.2f} (赢 {btc_wins} / 输 {btc_losses})")
    logger.info("")
    logger.info("───────── DB 记录（trades 表） ───────")
    logger.info(f"DB PnL: ${db_pnl:+.2f} (赢 {db_wins} / 输 {db_losses}, expired {db_expired})")
    logger.info("")
    logger.info(f"❗ 偏差: DB - 链上 = ${db_pnl - real_pnl:+.2f}")

    if args.fix_bankroll:
        from src.config.settings import INITIAL_BANKROLL
        new_bankroll = INITIAL_BANKROLL + real_pnl
        logger.info(f"")
        logger.info(f"✏️  写回 pnl_log: bankroll = ${new_bankroll:.2f}")
        conn = get_connection()
        conn.execute(
            "INSERT INTO pnl_log (total_pnl, bankroll, trade_count, win_count, loss_count) "
            "VALUES (?, ?, ?, ?, ?)",
            (real_pnl, new_bankroll, real_wins + real_losses, real_wins, real_losses),
        )
        conn.commit()
        conn.close()


if __name__ == "__main__":
    main()
