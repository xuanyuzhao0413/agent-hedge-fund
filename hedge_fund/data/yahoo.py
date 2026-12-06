"""Download one window per ticker and replay it as a fixed daily input."""

from __future__ import annotations

import json
from bisect import bisect_left, bisect_right
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from math import isfinite
from operator import attrgetter
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock
from typing import Callable, Literal, NoReturn, TypeVar

from pydantic import BaseModel, model_validator

from hedge_fund.data.cached import CachedDataClient, DEFAULT_CACHE_DIR
from hedge_fund.data.models import Price, PriceSnapshot
from hedge_fund.data.sessions import NEW_YORK

T = TypeVar("T")
_YAHOO_LOCK = RLock()


class YahooDataError(RuntimeError):
    """Yahoo data is unavailable or unsafe to replay."""


def query_yahoo(ticker: str, description: str, fetch: Callable[..., T]) -> T:
    import yfinance as yf

    # yfinance's error setting is process-wide. Keep app workers from racing
    # to restore it while another Yahoo request is still using it.
    with _YAHOO_LOCK:
        hide_exceptions = yf.config.debug.hide_exceptions
        yf.config.debug.hide_exceptions = False
        try:
            return fetch(yf.Ticker(ticker))
        except Exception as exc:
            raise YahooDataError(f"{ticker}: Yahoo Finance {description} failed: {exc}") from exc
        finally:
            yf.config.debug.hide_exceptions = hide_exceptions


class YahooPriceOnly:
    def _no_filed_history(self, *args, **kwargs) -> NoReturn:
        raise YahooDataError(
            "Yahoo Finance does not provide the filing-versioned data this strategy requires. "
            "Use market_analyst for historical runs or 'aihf analyze' for a current fundamentals Agent."
        )

    get_financial_metrics = _no_filed_history
    get_news = _no_filed_history
    get_insider_trades = _no_filed_history
    get_company_facts = _no_filed_history
    get_earnings = _no_filed_history
    get_earnings_history = _no_filed_history
    get_market_cap = _no_filed_history


class YahooDataClient(YahooPriceOnly):
    """Yahoo market prices and timestamped quotes for the CLI and TUI."""

    def __init__(self, *, live_quotes: bool = False) -> None:
        self._live_quotes = live_quotes

    def get_prices(self, ticker: str, start_date: str, end_date: str,
                   interval: str = "day", interval_multiplier: int = 1) -> list[Price]:
        if interval_multiplier != 1 or interval not in ("day", "minute"):
            raise YahooDataError("Yahoo Finance supports 1-day and 1-minute bars in this project")
        start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
        if start > end:
            raise YahooDataError("the start date must be on or before the end date")
        options = {"prepost": True} if interval == "minute" else {}
        history = query_yahoo(
            ticker, "download", lambda instrument: instrument.history(
                start=start.isoformat(), end=(end + timedelta(days=1)).isoformat(),
                interval="1d" if interval == "day" else "1m",
                auto_adjust=False, actions=True, timeout=15, **options,
            ),
        )
        if history.empty:
            return []
        if str(getattr(history.index, "tz", None)) != str(NEW_YORK):
            raise YahooDataError(f"{ticker}: expected bars in the New York time zone")
        fields = ["Open", "High", "Low", "Close", "Volume", "Stock Splits"]
        if not set(fields).issubset(history.columns) or history["Stock Splits"].isna().any():
            raise YahooDataError(f"{ticker}: Yahoo Finance returned incomplete OHLCV or split data")
        splits = history.index[history["Stock Splits"].ne(0)]
        if len(splits):
            raise YahooDataError(f"{ticker}: split on {splits[0].date()} within the data window. Choose a split-free window.")
        try:
            return [
                Price(time=stamp.date().isoformat() if interval == "day" else stamp.isoformat(),
                      open=open_, high=high, low=low, close=close, volume=volume)
                for stamp, open_, high, low, close, volume, _ in history[fields].sort_index().itertuples()
            ]
        except ValueError as exc:
            raise YahooDataError(f"{ticker}: invalid Yahoo Finance OHLCV: {exc}") from exc

    def get_snapshot(self, ticker: str) -> PriceSnapshot | None:
        info = query_yahoo(ticker, "quote", lambda instrument: instrument.get_info())
        now = datetime.now(timezone.utc).timestamp()
        quotes = []
        for session in ("preMarket", "regularMarket", "postMarket"):
            timestamp, price = info.get(f"{session}Time"), info.get(f"{session}Price")
            if (isinstance(timestamp, (float, int)) and 0 < timestamp <= now
                    and isinstance(price, (float, int)) and isfinite(price) and price > 0):
                quotes.append((timestamp, price))
        if not quotes:
            if self._live_quotes:
                raise YahooDataError(f"{ticker}: Yahoo Finance did not return a timestamped quote")
            return None
        timestamp, price = max(quotes)
        if self._live_quotes and now - timestamp > 60:
            raise YahooDataError(f"{ticker}: Yahoo Finance quote is older than one minute")
        return PriceSnapshot(ticker=ticker, price=price,
                             time=datetime.fromtimestamp(timestamp, timezone.utc).isoformat())


def cached_yahoo_data(*, live: bool = False) -> CachedDataClient:
    return CachedDataClient(YahooDataClient(live_quotes=live), cache_dir=DEFAULT_CACHE_DIR / "yfinance-v1", live=live)


class YahooDailySnapshot(YahooPriceOnly, BaseModel):
    """One recorded set of completed US daily bars, with inclusive dates."""

    schema_version: Literal[1] = 1
    source: Literal["yfinance"] = "yfinance"
    price_basis: Literal["split-adjusted-no-dividends"] = "split-adjusted-no-dividends"
    start: date
    end: date
    prices: dict[str, list[Price]]

    @model_validator(mode="after")
    def validate_bars(self) -> YahooDailySnapshot:
        if self.start > self.end or not self.prices:
            raise ValueError("the price snapshot must cover a non-empty date range and ticker set")
        start, end = self.start.isoformat(), self.end.isoformat()
        for ticker, bars in self.prices.items():
            if not bars:
                raise ValueError(f"{ticker}: the price snapshot contains no daily bars")
            previous = ""
            for bar in bars:
                if (date.fromisoformat(bar.time).isoformat() != bar.time
                        or not start <= bar.time <= end or bar.time <= previous):
                    raise ValueError(f"{ticker}: daily bars must be unique, sorted and within the snapshot range")
                if not all(isfinite(price) and price > 0 for price in (bar.open, bar.high, bar.low, bar.close)):
                    raise ValueError(f"{ticker}: non-finite or non-positive price on {bar.time}")
                if not bar.low <= min(bar.open, bar.close) <= max(bar.open, bar.close) <= bar.high or bar.volume < 0:
                    raise ValueError(f"{ticker}: invalid OHLCV on {bar.time}")
                previous = bar.time
        return self

    @classmethod
    def download(cls, tickers: list[str], start: date, end: date) -> YahooDailySnapshot:
        client = YahooDataClient()
        prices = {ticker: client.get_prices(ticker, start.isoformat(), end.isoformat())
                  for ticker in sorted(set(tickers))}
        try:
            return cls(start=start, end=end, prices=prices)
        except ValueError as exc:
            raise YahooDataError(str(exc)) from exc

    @classmethod
    def load(cls, path: Path) -> YahooDailySnapshot:
        return cls.model_validate_json(path.read_bytes())

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        output = NamedTemporaryFile(mode="wb", dir=path.parent, prefix=f".{path.name}.", delete=False)
        temporary = Path(output.name)
        try:
            with output:
                output.write(self._canonical_bytes())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    def fingerprint(self) -> str:
        return sha256(self._canonical_bytes()).hexdigest()

    def _canonical_bytes(self) -> bytes:
        return json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), allow_nan=False).encode()

    def require_coverage(self, tickers: list[str], start: date, end: date) -> None:
        missing = sorted(set(tickers) - self.prices.keys())
        if missing:
            raise YahooDataError(f"price snapshot is missing tickers: {', '.join(missing)}")
        if not self.start <= start <= end <= self.end:
            raise YahooDataError(f"price snapshot must cover {start} to {end}, including strategy warm-up")

    def get_prices(self, ticker: str, start_date: str, end_date: str,
                   interval: str = "day", interval_multiplier: int = 1) -> list[Price]:
        if interval != "day" or interval_multiplier != 1:
            raise YahooDataError("the Yahoo Finance data source only supports daily prices")
        start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
        self.require_coverage([ticker], start, end)
        bars = self.prices[ticker]
        left = bisect_left(bars, start.isoformat(), key=attrgetter("time"))
        right = bisect_right(bars, end.isoformat(), key=attrgetter("time"))
        return bars[left:right]

    def get_snapshot(self, ticker: str) -> NoReturn:
        raise YahooDataError("the Yahoo Finance data source only supports historical daily prices")
