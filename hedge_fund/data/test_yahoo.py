from datetime import date, datetime, timezone
from hashlib import sha256

import pandas as pd
import pytest
import yfinance as yf

from hedge_fund.data.yahoo import YahooDailySnapshot, YahooDataClient, YahooDataError


def test_download_translates_inclusive_dates_and_replays_exact_sessions(monkeypatch, tmp_path):
    frame = pd.DataFrame(
        {"Open": [101.0], "High": [103.0], "Low": [100.0], "Close": [102.0],
         "Volume": [200], "Stock Splits": [0.0]},
        index=pd.DatetimeIndex(["2025-01-03"], tz="America/New_York"),
    )
    calls = []

    class Ticker:
        def __init__(self, symbol):
            self.symbol = symbol

        def history(self, **kwargs):
            assert not yf.config.debug.hide_exceptions
            calls.append((self.symbol, kwargs))
            return frame

    monkeypatch.setattr(yf, "Ticker", Ticker)
    start, end = date(2025, 1, 3), date(2025, 1, 5)
    snapshot = YahooDailySnapshot.download(["SPY", "SPY"], start, end)
    assert len(calls) == 1
    assert calls[0][1] == {
        "start": "2025-01-03", "end": "2025-01-06", "interval": "1d",
        "auto_adjust": False, "actions": True, "timeout": 15,
    }
    assert snapshot.get_prices("SPY", "2025-01-03", "2025-01-03")[0].close == 102
    assert snapshot.get_prices("SPY", "2025-01-04", "2025-01-05") == []
    with pytest.raises(YahooDataError, match="warm-up"):
        snapshot.get_prices("SPY", "2025-01-02", "2025-01-03")
    with pytest.raises(YahooDataError, match="missing tickers"):
        snapshot.get_prices("AAPL", "2025-01-03", "2025-01-03")

    path = tmp_path / "daily.json"
    snapshot.save(path)
    assert YahooDailySnapshot.load(path) == snapshot
    assert sha256(path.read_bytes()).hexdigest() == snapshot.fingerprint()

    frame["Stock Splits"] = 2.0
    with pytest.raises(YahooDataError, match="split on 2025-01-03"):
        YahooDailySnapshot.download(["SPY"], start, end)


def test_network_failure_is_not_treated_as_empty_history(monkeypatch):
    class Ticker:
        def __init__(self, _symbol):
            pass

        def history(self, **kwargs):
            raise TimeoutError("connection timed out")

    initial = yf.config.debug.hide_exceptions
    monkeypatch.setattr(yf, "Ticker", Ticker)
    with pytest.raises(YahooDataError, match="SPY.*connection timed out"):
        YahooDailySnapshot.download(["SPY"], date(2025, 1, 3), date(2025, 1, 3))
    assert yf.config.debug.hide_exceptions == initial


def test_live_quote_uses_latest_trade_and_rejects_delayed_trade(monkeypatch):
    now = datetime.now(timezone.utc).timestamp()

    class Ticker:
        def __init__(self, _symbol):
            pass

        def get_info(self):
            return {"regularMarketTime": now - 300, "regularMarketPrice": 100,
                    "postMarketTime": now - 180, "postMarketPrice": 102}

    monkeypatch.setattr(yf, "Ticker", Ticker)
    quote = YahooDataClient().get_snapshot("SPY")
    assert quote.price == 102
    assert datetime.fromisoformat(quote.time).timestamp() == pytest.approx(now - 180)
    with pytest.raises(YahooDataError, match="older than one minute"):
        YahooDataClient(live_quotes=True).get_snapshot("SPY")
