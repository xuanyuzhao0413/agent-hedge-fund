"""Select replay inputs for Yahoo-backed funds."""

from datetime import date
from pathlib import Path

from hedge_fund.backtesting.fund import BacktestDataProvenance, FundBacktestResult
from hedge_fund.data.protocol import DataClient
from hedge_fund.data.yahoo import YahooDailySnapshot, YahooDataError, cached_yahoo_data
from hedge_fund.fund import Fund, FundSpec
from hedge_fund.pipeline.stages import mark_lookback_start
from hedge_fund.signals import ALPHA_MODEL_REGISTRY, LLMAgent

YAHOO_REPLAY_MODELS = frozenset({"momentum", "market_analyst"})
DEFAULT_MINUTE_LOOKBACK_DAYS = 7


def uses_llm(spec: FundSpec) -> bool:
    return any(issubclass(ALPHA_MODEL_REGISTRY[model.name], LLMAgent)
               for strategy in spec.strategies for model in strategy.models)


def validate_yahoo_mandate(spec: FundSpec) -> None:
    models = {model.name for strategy in spec.strategies for model in strategy.models}
    unsupported = sorted(models - YAHOO_REPLAY_MODELS)
    if unsupported:
        raise YahooDataError(
            f"Yahoo historical replay cannot run {', '.join(unsupported)}. "
            "Choose the market-agent or momentum mandate for replay, or use 'aihf analyze' "
            "for a current fundamentals Agent."
        )


def replay_inputs(fund: Fund, universe: list[str], start: date, end: date, *,
                  snapshot_path: Path | None = None, offline: bool = False) -> tuple[DataClient, YahooDailySnapshot | None]:
    if fund.spec.is_intraday:
        if snapshot_path is not None:
            raise YahooDataError("daily price snapshots are unavailable for minute backtests")
        return cached_yahoo_data(), None

    tickers = [*universe, fund.spec.benchmark]
    start_text = start.isoformat()
    warmup = [mark_lookback_start(start_text)]
    for _, staff in fund.strategies:
        for model in staff:
            if hasattr(model, "history_start"):
                warmup.append(model.history_start(start_text))
    first = date.fromisoformat(min(warmup))
    if offline:
        if snapshot_path is None:
            raise YahooDataError("--offline requires --price-snapshot")
        snapshot = YahooDailySnapshot.load(snapshot_path)
        snapshot.require_coverage(tickers, first, end)
    else:
        snapshot = YahooDailySnapshot.download(tickers, first, end)
        if snapshot_path:
            snapshot.save(snapshot_path)
    return snapshot, snapshot


def record_yahoo_input(result: FundBacktestResult, snapshot: YahooDailySnapshot | None) -> None:
    result.data_provenance = BacktestDataProvenance(
        source="yfinance", price_basis=(snapshot.price_basis if snapshot else "split-adjusted-no-dividends"),
        snapshot_sha256=snapshot.fingerprint() if snapshot else None,
    )
