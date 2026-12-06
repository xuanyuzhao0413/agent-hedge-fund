# AI Hedge Fund

This is a proof of concept for an AI-powered hedge fund. The goal of this project is to explore the use of AI to make trading decisions. This project is for **educational** purposes only and is not intended for real trading or investment.

<img width="2400" height="1460" alt="image" src="https://github.com/user-attachments/assets/e3985623-c226-4c1a-a587-e03fb4eca31e" />


Note: the system does not actually make any trades.

[![Twitter Follow](https://img.shields.io/twitter/follow/virattt?style=social)](https://twitter.com/virattt)

## Disclaimer

This project is for **educational and research purposes only**.

- Not intended for real trading or investment
- No investment advice or guarantees provided
- Creator assumes no liability for financial losses
- Consult a financial advisor for investment decisions
- Past performance does not indicate future results

By using this software, you agree to use it solely for learning purposes.

## How to Install

```bash
pipx install aihf
```

(or `uv tool install aihf`, or `pip install aihf` into an environment of your choice)

Then run it from anywhere:

```bash
aihf
```

### API keys

This checkout uses yfinance for market data and current financial statements. Rule-based funds run without API keys. LLM agents use a key for the selected model provider. Configure it in the project’s `.env` or in `~/.hedge-fund/.env`. Shell variables take precedence.

## How to Run

### 用 DeepSeek 跑 Agent

在项目根目录的 `.env` 设置 `DEEPSEEK_API_KEY`。在线获取 Yahoo 数据时，按需在终端设置本机代理。

```bash
export HTTP_PROXY=http://127.0.0.1:7897
export HTTPS_PROXY="$HTTP_PROXY"

# 根据 Yahoo 的最新季度财报生成一份 Buffett 分析
./venv/bin/aihf --model deepseek-flash analyze AAPL --agent buffett

# 用历史量价驱动 Market Analyst，走完信号、风控和模拟撮合
./venv/bin/aihf --model deepseek-flash backtest hedge_fund/fund/market-agent.yaml \
  --universe AAPL --start 2025-01-02 --end 2025-01-10

# 或者打开界面，在 Backtesting 中选择 market-agent
./venv/bin/aihf --model deepseek-flash
```

`analyze` 支持 Buffett、Graham、Munger、Lynch 和 Druckenmiller，使用 Yahoo 当前可见的季度报表及估值。历史回测和纸面交易可用 `market_analyst` 或 `momentum`。需要历史披露版本和财报事件的旧策略会提示更换策略。Yahoo 的分钟行情受历史窗口和报价延迟限制，纸面分钟模式会跳过缺失或过期的基准报价。

### yfinance 日线回测

用自带的周度动量策略体验无需数据 Key 和 LLM Key 的 CLI 回测。请在这个项目目录内使用 Python 3.12 安装。

```bash
python3.12 -m venv venv
source venv/bin/activate
python -m pip install .
```

如果你的行情请求需要经过本机代理，可以在当前终端设置以下环境变量。端口应与你的代理配置一致。

```bash
export HTTP_PROXY=http://127.0.0.1:7897
export HTTPS_PROXY="$HTTP_PROXY"
```

首次运行会为股票池和 SPY 各下载一次日线，包含 20 个交易日动量所需的预热历史，并保存行情快照和回测结果。

```bash
aihf backtest hedge_fund/fund/momentum.yaml \
  --data-source yfinance --universe AAPL,MSFT,NVDA \
  --start 2025-01-02 --end 2025-01-31 \
  --price-snapshot outputs/yahoo-prices.json --out outputs/online.json
```

使用同一份行情快照离线复跑，无需网络或代理。

```bash
aihf backtest hedge_fund/fund/momentum.yaml \
  --data-source yfinance --offline --universe AAPL,MSFT,NVDA \
  --start 2025-01-02 --end 2025-01-31 \
  --price-snapshot outputs/yahoo-prices.json --out outputs/offline.json
cmp outputs/online.json outputs/offline.json
```

策略在调仓日收盘后形成信号，下一交易日按收盘价模拟成交。结果的 `data_provenance` 记录行情源、价格口径和日线快照 SHA-256。价格使用 Yahoo 的拆股调整 OHLC，收益和基准曲线均不计股息。如果下载区间（含预热）出现拆股，请更换回测区间。CLI 默认使用 yfinance，`--data-source yfinance` 也可以显式指定。

### Interactive app

```bash
aihf
```

With no arguments, this launches the interactive terminal app. It has two modes:

- **Paper trading** — your funds, each with a ledger of real market days and fake money. Highlight a fund to see what its next run will do; press enter to run it through the next completed session (an approval step shows the exact decision about to execute before anything trades), `s` for its full session history, `h`/`r` for the kill switch. Build a new fund from the same list: strategies, capital, cadence, tickers, and it is live. Every session is appended to a hash-chained ledger in `~/.hedge-fund/paper/<name>/`, so NAV is a track record, not a reset.
- **Backtesting** — replay a fund over history and watch its equity curve draw against its benchmark. Results are saved to `~/.hedge-fund/research/`. Fund definitions live in `~/.hedge-fund/mandates/` and carry no tickers; you pick the universe per backtest.



## Development

```bash
git clone https://github.com/virattt/ai-hedge-fund.git
cd ai-hedge-fund
poetry install
poetry run aihf
poetry run pytest hedge_fund
```

## How to Contribute

1. Fork the repository
2. Create a feature branch
3. Commit your changes
4. Push to the branch
5. Create a Pull Request

**Important**: Please keep your pull requests small and focused. This will make it easier to review and merge.

## Feature Requests

If you have a feature request, please open an [issue](https://github.com/virattt/ai-hedge-fund/issues) and make sure it is tagged with `enhancement`.

## License

This project is licensed under the MIT License - see the LICENSE file for details.
