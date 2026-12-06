"""A long-only momentum baseline using completed daily closing prices."""

from datetime import date, timedelta
from math import isfinite

from hedge_fund.data.bars import is_intraday
from hedge_fund.data.protocol import DataClient
from hedge_fund.data.sessions import previous_day
from hedge_fund.models import Signal
from hedge_fund.signals.base import QuantModel


class MomentumModel(QuantModel):
    investment_approach = "long_only"

    def __init__(self, *, lookback_sessions: int = 20) -> None:
        if type(lookback_sessions) is not int or lookback_sessions < 1:
            raise ValueError("momentum lookback_sessions must be a positive integer")
        self._lookback = lookback_sessions

    @property
    def name(self) -> str:
        return "momentum"

    def history_start(self, as_of: str) -> str:
        # Allow for weekends, exchange holidays and short gaps in history.
        return (date.fromisoformat(as_of) - timedelta(days=2 * self._lookback + 7)).isoformat()

    def predict(self, ticker: str, date: str, data_client: DataClient) -> Signal:
        cutoff = previous_day(date[:10]) if is_intraday(date) else date
        bars = sorted(
            (bar for bar in data_client.get_prices(ticker, self.history_start(cutoff), cutoff)
             if bar.time[:10] <= cutoff),
            key=lambda bar: bar.time,
        )
        if len(bars) <= self._lookback:
            return Signal(model_name=self.name, ticker=ticker, date=date, value=0.0,
                          reasoning="Insufficient daily history", metadata={"abstained": True})
        first, last = bars[-self._lookback - 1], bars[-1]
        if not all(isfinite(bar.close) and bar.close > 0 for bar in (first, last)):
            raise ValueError(f"{ticker}: invalid close in momentum window ending {date}")
        change = last.close / first.close - 1.0
        return Signal(
            model_name=self.name, ticker=ticker, date=date,
            value=self._normalize_to_signal(change / 0.10, low=0.0),
            reasoning=f"{self._lookback}-session price return: {change:+.2%}",
            metadata={"price_return": change, "first_session": first.time[:10], "last_session": last.time[:10]},
        )
