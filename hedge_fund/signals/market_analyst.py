"""LLM research agent whose historical inputs are available from Yahoo OHLCV."""

from dataclasses import dataclass
from hashlib import sha256
from math import isfinite
from statistics import mean, pstdev

from hedge_fund.data.bars import is_intraday
from hedge_fund.data.protocol import DataClient
from hedge_fund.data.sessions import previous_day
from hedge_fund.features.snapshot import InsufficientData
from hedge_fund.signals.llm_agent import LLMAgent
from hedge_fund.signals.momentum import MomentumModel


@dataclass(frozen=True)
class MarketSnapshot:
    ticker: str
    observations: str

    @property
    def content_hash(self) -> str:
        return sha256(self.observations.encode()).hexdigest()

    def render(self, blind: bool = False) -> str:
        return self.observations if blind else f"{self.ticker}\n{self.observations}"


class MarketAnalyst(LLMAgent):
    investment_approach = "long_short"

    def __init__(self, *, lookback_sessions: int = 20, **kwargs) -> None:
        self._window = MomentumModel(lookback_sessions=lookback_sessions)
        self._lookback = lookback_sessions
        super().__init__(**kwargs)

    @property
    def name(self) -> str:
        return "market_analyst"

    def history_start(self, as_of: str) -> str:
        return self._window.history_start(as_of)

    def get_system_prompt(self) -> str:
        return (
            "You are a technical equity research analyst. Assess trend, drawdown, volatility, and "
            "volume using only the observed prices and volume in the prompt. Do not infer a ticker, "
            "earnings, news, or future prices. If the evidence conflicts, prefer a neutral view. "
            'Respond with JSON containing "signal" ("bullish", "bearish", or "neutral"), "confidence" (0-100), '
            "and reasoning (a short explanation grounded in supplied observations)."
        )

    def build_snapshot(self, ticker: str, date: str, data_client: DataClient) -> MarketSnapshot:
        cutoff = previous_day(date[:10]) if is_intraday(date) else date
        bars = sorted(
            (bar for bar in data_client.get_prices(ticker, self.history_start(cutoff), cutoff)
             if bar.time[:10] <= cutoff),
            key=lambda bar: bar.time,
        )[-self._lookback - 1:]
        if len(bars) <= self._lookback:
            raise InsufficientData(f"{ticker}: need {self._lookback + 1} completed closes")
        closes = [bar.close for bar in bars]
        if not all(isfinite(close) and close > 0 for close in closes):
            raise ValueError(f"{ticker}: invalid close in market analyst window ending {cutoff}")
        returns = [close / prior - 1 for prior, close in zip(closes, closes[1:])]
        avg_volume = mean(bar.volume for bar in bars[:-1])
        volume = f"{bars[-1].volume / avg_volume:.2f}x" if avg_volume else "unavailable"
        return MarketSnapshot(ticker, "\n".join((
            "Completed daily OHLCV observations",
            f"{self._lookback}-session price return: {closes[-1] / closes[0] - 1:+.2%}",
            f"Last {min(5, self._lookback)} daily returns: {', '.join(f'{r:+.2%}' for r in returns[-5:])}",
            f"Daily return volatility: {pstdev(returns):.2%}",
            f"Close relative to the highest close in the window: {closes[-1] / max(closes) - 1:+.2%}",
            f"Last session volume relative to preceding sessions: {volume}",
        )))

    def build_intraday_prompt(self, ticker: str, date: str, data_client: DataClient) -> str:
        return "The observations use completed daily sessions before this trading day."
