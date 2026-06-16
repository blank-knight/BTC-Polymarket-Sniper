# BTC Sniper — Polymarket BTC 5分钟 Up/Down 交易机器人

> **项目状态**: v0.10 — 实盘已上线运行，持续迭代中
> **代码仓库**: https://github.com/blank-knight/polymarket-btc-15-min-bot
> **最后更新**: 2026-06-16

---

## 一、项目概述

### 这是什么？

一个针对 Polymarket 上 BTC 5分钟 Up/Down 市场的自动化交易机器人。

**市场机制**：Polymarket 每 5 分钟开一个 BTC Up/Down 市场，开局时锁定一个 "Price to Beat" (PTB)，5 分钟后如果 BTC 现价 > PTB 则 Up 赢（每股兑 $1），反之 Down 赢。

**赚钱逻辑**：
1. BTC 价格实时变动，但 Polymarket 的盘口价格有滞后
2. 当 BTC 实际走势已经明确了方向，而 Polymarket 价格还没完全反映时，就存在 Edge（期望正收益）
3. Bot 用数学模型估算概率，当模型概率与市场价格的差（Edge）超过门槛时下单

### 核心数据

- **语言**: Python 3.12+
- **代码规模**: ~2800 行，36 个 Python 文件
- **本金**: ~$52 USDC (Polygon 链)
- **交易频率**: 每个市场最多下单一次，每 5 分钟一个市场，理论每天 ~288 个机会

---

## 二、系统架构

```
┌──────────────────────────────────────────────────────────────┐
│                        主循环 (scheduler.py)                   │
│                    每 10 秒检查一次状态                          │
├──────────┬──────────┬──────────┬──────────┬─────────────────┤
│  新市场   │  策略    │  狙击    │  结算    │  聪明钱包        │
│  发现     │  评估    │  窗口    │  回收    │  跟单            │
└────┬─────┴────┬─────┴────┬─────┴────┬─────┴────┬────────────┘
     │          │          │          │          │
     ▼          ▼          ▼          ▼          ▼
┌─────────┐ ┌────────┐ ┌────────┐ ┌────────┐ ┌────────────┐
│  Gamma  │ │ 信号   │ │ 狙击   │ │ 链上   │ │  Data API  │
│  API    │ │ 引擎   │ │ 模块   │ │ 验证   │ │  钱包监控   │
│ (市场)  │ │(3层)   │ │(60s)   │ │(FOK确认)│ │            │
└─────────┘ └────────┘ └────────┘ └────────┘ └────────────┘
     ▲          ▲          ▲          ▲          ▲
     │          │          │          │          │
     └──────────┴──────────┴──────────┴──────────┘
                        │
                ┌───────────────┐
                │  PriceManager │ ← Binance WS/REST 实时价格
                │  (BTC 现货)    │ ← K线数据 (15m/1h/4h/1d)
                └───────────────┘
                        ▲
                ┌───────────────┐
                │ FastPriceBeat │ ← 3层PTB获取: WS→REST→Playwright
                │ (Price to Beat)│
                └───────────────┘
```

### 模块清单

| 模块 | 文件 | 功能 |
|------|------|------|
| 主循环 | `scheduler.py` | 5分钟轮转、信号→决策→执行→结算全流程 |
| 价格管理 | `price/price_manager.py` | Binance WS/REST 实时BTC价格 + 技术指标 |
| WS价格流 | `price/binance_ws.py` | WebSocket 实时成交流，记录历史成交 |
| REST价格 | `price/binance_rest.py` | K线获取，PTB快取 |
| 市场发现 | `market/gamma_client.py` | Polymarket Gamma API → 发现/解析 5m 市场 |
| PTB获取 | `market/fast_price_beat.py` | 3层级 PTB: WS成交→REST K线→Playwright兜底 |
| 订单簿 | `market/orderbook.py` | 获取真实买卖价（含滑点） |
| 信号引擎 | `signal/signal_engine.py` | 三层信号: 趋势+动量+定价偏差 |
| 概率模型 | `decision/probability.py` | 对数收益正态近似 → P(BTC>PTB) |
| Kelly仓位 | `decision/kelly_sizer.py` | Quarter-Kelly 仓位计算 |
| 风控 | `risk/risk_manager.py` | 日亏损/连亏/仓位/波动率暂停 |
| 交易执行 | `execution/trader.py` | Taker(FOK)/Maker(GTC) 双模式 |
| 最后狙击 | `signal/last_minute_sniper.py` | 结算前60秒价格滞后套利 |
| 聪明钱包 | `signal/smart_wallet_tracker.py` | 跟踪高胜率交易者，自动跟单 |
| 策略优化 | `signal/strategy_optimizer.py` | 从历史数据自适应调整参数 |
| 价格记录 | `price/price_recorder.py` | 60秒快照，用于回测/分析 |
| 数据库 | `utils/db.py` | SQLite 5表: markets/prices/signals/trades/pnl_log |
| 对账 | `reconcile.py` | 链上核对交易状态 |

---

## 三、核心策略详解

### 策略一：三层信号引擎

这是早期主力策略，多时间框架分析：

| 层 | 名称 | 信号来源 | 判断内容 |
|----|------|----------|----------|
| Layer 1 | 趋势方向 | 4h/12h/24h K线 | BTC 长期涨/跌趋势（需 ≥2 个时间框共振） |
| Layer 2 | 动量确认 | BTC现价 vs PTB | 当前BTC相对开盘价的偏移方向 |
| Layer 3 | 定价偏差 | Polymarket UP/DOWN价格 | 检测某方向是否被市场低估 |

**安全阀（止损机制）**：
- RSI > 75 或 < 25 → 不入场（超买/超卖）
- 趋势速度衰减到 30% 以下 → 不入场
- ~~接近整数关口/布林带~~ → 已放宽（实盘模式）

### 策略二：秒开差值狙击（主力策略）

**核心思路**：新市场开盘后，只要 BTC 和 PTB 的差值超过阈值，用概率模型计算 Edge，够大就立即下单。

**流程**：
1. 新市场开盘，获取 PTB
2. 每 10 秒检查 BTC vs PTB 差值
3. 差值 > 0.02%（约 $14）→ 触发评估
4. 用对数收益正态近似计算真实概率和 Edge
5. Edge > 动态门槛 → 方向反转检查 → 下单

**概率模型（v0.10 核心升级）**：
```
r = ln(btc_now / ptb)                          # 当前对数收益
σ_t = σ_5m × √(remaining_seconds / 300)        # 时间缩放波动率
P(Up赢) = Φ(r / σ_t)                           # 正态CDF

Edge = P(model) - market_price
```

替代了原来的 `edge = abs(change) * 20` 魔法数公式。

### 策略三：最后时刻狙击（收尾策略）

结算前 60 秒的确定性套利：
- 此时 BTC 方向已经几乎确定（5分钟趋势极少反转）
- 但 Polymarket 价格可能还没调整到位
- Edge 计算 + 真实 orderbook 价格检查 → 立即吃单

### 策略四：聪明钱包跟单

跟踪 Polymarket 上已知的高胜率交易者：
- 每 30 秒拉取目标钱包的最新交易
- 新建仓触发跟单信号
- 信心分数 = 胜率(40%) + BTC专注度(30%) + 经验(20%) + 近期趋势(10%)
- 目前跟踪: `NebulaDrive` (0x08ea...)

---

## 四、风控体系

| 风控项 | 参数 | 说明 |
|--------|------|------|
| 单笔仓位上限 | 5% bankroll | Quarter-Kelly，不贪 |
| 最大买入价 | $0.60 | 不追高价（赔率不够） |
| 单日最大亏损 | 10% bankroll | 触发后停交易 |
| 单日最大交易 | 200 笔 | 防过度交易 |
| 连亏暂停 | 连亏2次→停30分钟 | 连亏3次→停60分钟 |
| 波动率暂停 | 波动 > 基准3倍 | 极端行情保护 |
| 防重复下单 | 已交易市场 set | 同一市场只下一次 |
| 二次价格确认 | 方向反转检查 | 下单前重新确认BTC方向 |
| Taker费率 | 0.072×p×(1-p) | PnL自动扣除 |

---

## 五、实盘执行细节

### Taker/Maker 双模式
- **强信号 (Edge ≥ 5%)**: 直接 Taker 吃单 (FOK)，容忍 2 档滑点
- **中等信号**: ~~Maker 挂限价单~~ → 实盘验证 $52 本金挂单基本不成交，已全改为 Taker

### 链上结算验证
- 每笔交易结算后查询链上订单状态
- 三态判断：`filled` / `unfilled` / `unknown`（RPC抖动按已成交处理）
- `unfilled` 标记为 expired，不计入 PnL
- 提供 `reconcile.py` 做手动链上核对

### Bankroll 恢复
- v0.10: 启动时从 DB 累计历史 PnL，避免重启后 bankroll 退回初始值
- 每次结算后刷新

---

## 六、版本迭代历史

| 版本 | 核心更新 |
|------|----------|
| v1.0 (初始) | 14步全链路完成：价格流→市场发现→信号引擎→Kelly→风控→执行→结算→回测 |
| v0.3 修复 | 防重复下单 + 结算触发修复 + PnL记录 + 命令行工具 |
| v0.6 实盘 | 实盘交易 + 秒开策略 + 流动性检查 + Kelly仓位管理 |
| v0.7 | 动态 Edge 门槛（基于波动率自适应）+ 全 Taker 模式 + 链上结算验证 |
| v0.8 | 聪明钱包跟单模块（跟踪 NebulaDrive） |
| v0.9 | 修复重复下单 + 波动率过滤 + PTB 严格校验 |
| **v0.10** | **概率模型重写（对数正态近似替代魔法数）+ 快速PTB获取器(WS→REST→Playwright) + 三态订单验证 + Bankroll恢复** |

---

## 七、技术栈

| 组件 | 技术 |
|------|------|
| 语言 | Python 3.12 |
| 异步框架 | asyncio + aiohttp |
| 实时价格 | Binance WebSocket + REST API |
| 交易接口 | py_clob_client (Polymarket CLOB SDK) |
| 浏览器自动化 | Playwright (Chromium，PTB 兜底) |
| 数据库 | SQLite |
| 数据分析 | NumPy |
| 链交互 | Polygon (Chain ID 137) |

---

## 八、运行方式

```bash
# 安装依赖
pip install py_clob_client aiohttp websockets python-dotenv pytz numpy playwright
playwright install chromium

# 配置 .env
cp .env.example .env
# 编辑 .env 填入: POLYGON_PRIVATE_KEY, POLYMARKET_FUNDER, CLOB_API_KEY/SECRET/PASSPHRASE

# 单次扫描（测试）
python main.py

# 24/7 持续运行
python main.py --run

# 交易汇总
python main.py --summary
```

---

## 九、已知问题 & 后续方向

### 已知问题
1. **PTB 获取偶有延迟**: 虽已升级到 3 层快速获取，Playwright 兜底仍需 3-5 秒
2. **小额本金限制**: $52 本金做 Maker 挂单不现实，只能 Taker，吃手续费
3. **Polymarket 封 IP**: 台湾 IP 被 CLOB 封锁，需要东京 VPN
4. **网络稳定性**: 国内连 Binance/Polymarket 常有 SSL 失败

### 后续方向
- [ ] 扩大本金 → 可同时跑 Taker + Maker 策略
- [ ] 多市场覆盖（ETH Up/Down、其他币种）
- [ ] ML 模型替代正态近似（用历史数据训练）
- [ ] 做市策略复活（本金 ≥ $500 时启用被动做市赚 spread + liquidity rewards）
- [ ] 更多聪明钱包加入跟单池
- [ ] 部署到东京 VPS 降低延迟

---

## 十、项目文件结构

```
polymarket-btc-15min-bot/
├── main.py                          # 入口: --run/--summary/单次扫描
├── reconcile.py                     # 链上对账工具
├── .env                             # 钱包/API 配置 (不提交 git)
├── data/
│   └── btc_15m_bot.db              # SQLite 数据库
├── src/
│   ├── config/
│   │   ├── settings.py              # 所有配置参数
│   │   └── deployment.py            # 部署配置
│   ├── price/
│   │   ├── binance_ws.py            # Binance WebSocket
│   │   ├── binance_rest.py          # Binance REST API
│   │   ├── price_manager.py         # 价格管理器 + 技术指标
│   │   └── price_recorder.py        # 价格快照记录
│   ├── market/
│   │   ├── gamma_client.py          # Polymarket Gamma API
│   │   ├── price_beat_fetcher.py    # PTB (Playwright 版)
│   │   ├── fast_price_beat.py       # PTB (快速版, 3层级)
│   │   ├── fast_price_beat.py       # 真实买入价
│   │   └── orderbook.py             # 订单簿
│   ├── signal/
│   │   ├── signal_engine.py         # 三层信号引擎
│   │   ├── last_minute_sniper.py    # 最后60秒狙击
│   │   ├── smart_wallet_tracker.py  # 聪明钱包跟单
│   │   └── strategy_optimizer.py    # 自适应参数优化
│   ├── decision/
│   │   ├── probability.py           # 对数正态概率模型
│   │   └── kelly_sizer.py           # Kelly 仓位计算
│   ├── execution/
│   │   └── trader.py                # 交易执行 (Taker/Maker)
│   ├── risk/
│   │   └── risk_manager.py          # 风控
│   ├── utils/
│   │   ├── db.py                    # SQLite
│   │   └── logger.py                # 日志
│   └── scheduler.py                 # 主循环调度
├── tests/
│   ├── test_step2.py
│   ├── test_step34.py
│   ├── test_step6.py
│   └── test_step12_backtest.py
└── memory-bank/
    ├── progress.md
    ├── architecture.md
    ├── strategy-research.md
    └── ...
```

---

*文档由莉雅整理，如有问题请联系 axibawa*
