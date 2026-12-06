"""Current Yahoo financial statements for a standalone fundamentals analysis."""

from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from math import isfinite
from numbers import Real

from hedge_fund.data.sessions import NEW_YORK
from hedge_fund.data.yahoo import YahooDataError, query_yahoo


@dataclass(frozen=True)
class CurrentFundamentals:
    ticker: str
    observed_at: str
    body: str

    @property
    def content_hash(self) -> str:
        return sha256(self.render().encode()).hexdigest()

    def render(self, blind: bool = False) -> str:
        subject = "Company" if blind else self.ticker
        return f"{subject} | Current Yahoo Finance snapshot observed at {self.observed_at}\n{self.body}"


def _number(value) -> float | None:
    if isinstance(value, Real) and isfinite(value):
        return float(value)
    return None


def _row(label: str, value, *, percentage: bool = False) -> str | None:
    number = _number(value)
    if number is None:
        return None
    return f"{label}: {number:.2%}" if percentage else f"{label}: {number:,.4g}"


def get_current_fundamentals(ticker: str) -> CurrentFundamentals:
    income, balance, cash, info = query_yahoo(
        ticker, "current fundamentals", lambda instrument: (
            instrument.get_income_stmt(freq="quarterly"),
            instrument.get_balance_sheet(freq="quarterly"),
            instrument.get_cash_flow(freq="quarterly"),
            instrument.get_info(),
        ),
    )
    observed = datetime.now(NEW_YORK)
    groups = (
        (income, ("TotalRevenue", "GrossProfit", "OperatingIncome", "NetIncome", "DilutedEPS")),
        (balance, ("StockholdersEquity", "TotalDebt", "CurrentAssets", "CurrentLiabilities")),
        (cash, ("OperatingCashFlow", "CapitalExpenditure", "FreeCashFlow")),
    )
    periods = sorted({stamp for frame, _ in groups for stamp in frame.columns
                      if stamp.date() <= observed.date()}, reverse=True)[:4]
    if not periods or income.empty:
        raise YahooDataError(f"{ticker}: Yahoo Finance has no usable quarterly income statements")
    lines = [
        "This is the latest snapshot, including any revisions already visible at observation time.",
        "Quarter labels are fiscal period ends. Publication dates are unavailable.",
        f"Financial statement currency: {info.get('financialCurrency') or 'unspecified'}",
    ]
    for label, field in (("Market cap", "marketCap"), ("Trailing P/E", "trailingPE"),
                         ("Current ratio", "currentRatio"), ("Profit margin", "profitMargins"),
                         ("Return on equity", "returnOnEquity")):
        item = _row(label, info.get(field), percentage=field in {"profitMargins", "returnOnEquity"})
        if item:
            lines.append(item)
    for period in periods:
        metrics = []
        for frame, names in groups:
            if period in frame:
                for name in names:
                    item = _row(name, frame[period].get(name))
                    if item:
                        metrics.append(item)
        if metrics:
            lines.append(f"Fiscal quarter ending {period.date()} | {', '.join(metrics)}")
    return CurrentFundamentals(ticker, observed.isoformat(timespec="seconds"), "\n".join(lines))
