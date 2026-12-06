"""Backtesting: pick a mandate and a window, load Yahoo data, replay with a live board."""

from __future__ import annotations

from datetime import date as _date
from datetime import timedelta
from pathlib import Path

from rich.console import Group
from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.screen import Screen
from textual.widgets import (
    ContentSwitcher,
    Footer,
    Input,
    Label,
    OptionList,
    Static,
)
from textual.widgets.option_list import Option

from hedge_fund import paths
from hedge_fund.backtesting import (
    backtest_fund,
    build_schedule,
    DailyValuation,
    FundBacktestResult,
    performance_metrics,
)
from hedge_fund.backtesting.research import last_universe, save_result
from hedge_fund.backtesting.fund import replay_grid
from hedge_fund.backtesting.yahoo import (
    DEFAULT_MINUTE_LOOKBACK_DAYS,
    record_yahoo_input,
    replay_inputs,
    uses_llm,
    validate_yahoo_mandate,
)
from hedge_fund.brokers import Fill
from hedge_fund.fund import discover_funds, Fund, FundSpec, normalize_universe
from hedge_fund.pipeline import CycleRecord
from hedge_fund.data.sessions import completed_through
from hedge_fund.data.yahoo import YahooDataError
from hedge_fund.scorecard import score
from hedge_fund.tui.home import demand_run_keys, HomeScreen
from hedge_fund.tui.palette import BRIGHT, CYAN, GREEN, MUTED, RED, TEXT
from hedge_fund.tui.report import tape_table
from hedge_fund.tui.scorecard_view import analyst_table, strategy_table
from hedge_fund.tui.shared import (
    BACKTEST_WEEKS,
    fund_label,
    render_area_chart,
    UNIVERSE_PRESETS,
    valid_date,
)
from hedge_fund.tui.widgets import first_selectable, StatTiles


class BacktestScreen(Screen):
    """Replay a Yahoo-backed mandate with a live equity curve."""

    BINDINGS = [Binding("escape", "back", "back")]

    def __init__(self, spec: FundSpec | None = None) -> None:
        super().__init__()
        self._spec = spec  # preselected by the mandate picker or the builder
        self._preselected = spec is not None
        self._specs: list[FundSpec | None] = []
        self._phase = "pick"
        self._dates: list[str] = []
        self._nav: list[float] = []
        self._benchmark_nav: list[float] = []
        self._n_cycles = 0
        self._periods_per_year = 252
        self._tape: list[tuple[str, Fill, int]] = []  # (as_of, fill, shares after)

    def compose(self) -> ComposeResult:
        with ContentSwitcher(initial="bt-pick", id="bt-panes"):
            with Vertical(id="bt-pick", classes="pane"):
                yield Label("Which mandate?", classes="q")
                yield OptionList(id="fund-list")
                yield Static("", id="no-funds", classes="hint")
            with Vertical(id="bt-dates", classes="pane"):
                yield Label("Time-travel window", classes="q")
                yield Static(Text("tickers to trade", style=MUTED))
                yield Input(
                    placeholder=f"e.g. {', '.join(UNIVERSE_PRESETS[:5])}",
                    id="bt-tickers",
                )
                yield Static(Text("from (YYYY-MM-DD)", style=MUTED))
                yield Input(id="start-input")
                yield Static(Text("to (YYYY-MM-DD)", style=MUTED))
                yield Input(id="end-input")
            with VerticalScroll(id="bt-run", classes="pane"):
                yield Static("", id="phase-line")
                yield StatTiles(id="stats", classes="hidden")
                with Vertical(id="curve-box", classes="hidden"):
                    yield Static("", id="curve")
                with Vertical(id="tape-box", classes="hidden"):
                    yield Static("", id="tape")
                yield Static("", id="cycle-line")
                yield Static("", id="result-summary", classes="hidden")
                yield Static("", id="scorecard", classes="hidden")
                yield OptionList(
                    Option("Back to home", id="bt-home"),
                    id="bt-done-menu",
                    classes="hidden",
                )
        yield Footer()

    def on_mount(self) -> None:
        if self._spec is not None:
            self._begin_dates()
            return
        entries = discover_funds(paths.MANDATES_DIR)
        self._specs = [entry.spec for entry in entries]
        fund_list = self.query_one("#fund-list", OptionList)
        if not self._specs:
            self.query_one("#no-funds", Static).update(
                Text("No mandates yet — build one first. Esc to go back.",
                     style=MUTED)
            )
            return
        for entry in entries:
            if entry.spec is None:
                fund_list.add_option(Option(Text(f"{entry.path.name} — Unavailable\n{entry.error}"), disabled=True))
            else:
                try:
                    validate_yahoo_mandate(entry.spec)
                except YahooDataError as exc:
                    fund_list.add_option(Option(Text(f"{entry.path.name} — {exc}"), disabled=True))
                else:
                    fund_list.add_option(Option(Text(fund_label(entry.spec))))
        fund_list.highlighted = first_selectable(fund_list)
        fund_list.focus()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool:
        # No stepping out mid-run: the worker threads are warming caches and
        # replaying the fund; leaving the screen would orphan them.
        if action == "back" and self._phase == "run":
            return False
        return True

    def action_back(self) -> None:
        pane = self.query_one("#bt-panes", ContentSwitcher).current
        if pane == "bt-dates" and not self._preselected:
            self._phase = "pick"
            self.query_one("#bt-panes", ContentSwitcher).current = "bt-pick"
            self.query_one("#fund-list", OptionList).focus()
        else:
            self.app.pop_screen()

    @on(OptionList.OptionSelected, "#fund-list")
    def _pick_fund(self, event: OptionList.OptionSelected) -> None:
        self._spec = self._specs[event.option_index]
        if self._spec is None:
            return
        self._begin_dates()

    def _begin_dates(self) -> None:
        assert self._spec is not None
        self._phase = "dates"
        today = _date.today()
        tickers = self.query_one("#bt-tickers", Input)
        start = self.query_one("#start-input", Input)
        end = self.query_one("#end-input", Input)
        if not tickers.value:
            last = last_universe(self._spec.name)
            if last:
                tickers.value = ", ".join(last)
        if not start.value:
            lookback = (timedelta(days=DEFAULT_MINUTE_LOOKBACK_DAYS) if self._spec.is_intraday
                        else timedelta(weeks=BACKTEST_WEEKS))
            start.value = (today - lookback).isoformat()
        if not end.value:
            end.value = today.isoformat()
        self.query_one("#bt-panes", ContentSwitcher).current = "bt-dates"
        tickers.focus()

    @on(Input.Submitted, "#bt-tickers")
    def _submit_tickers(self, event: Input.Submitted) -> None:
        self.query_one("#start-input", Input).focus()

    @on(Input.Submitted, "#start-input")
    def _submit_start(self, event: Input.Submitted) -> None:
        self.query_one("#end-input", Input).focus()

    @on(Input.Submitted, "#end-input")
    def _submit_end(self, event: Input.Submitted) -> None:
        assert self._spec is not None
        start = self.query_one("#start-input", Input).value.strip()
        end = event.value.strip()
        for value in (start, end):
            ok = valid_date(value)
            if ok is not True:
                self.notify(ok, severity="error")
                return
        if end <= start:
            self.notify(f"End must be after {start}.", severity="error")
            return
        try:
            universe = normalize_universe(
                self.query_one("#bt-tickers", Input).value.replace(",", " ").split())
        except ValueError:
            self.notify("Enter at least one ticker.", severity="error")
            self.query_one("#bt-tickers", Input).focus()
            return
        try:
            validate_yahoo_mandate(self._spec)
        except YahooDataError as exc:
            self.notify(str(exc), severity="error")
            return

        def resume() -> None:
            if demand_run_keys(self.app, resume, needs_llm=uses_llm(self._spec)):
                self._begin(start, end, universe)
        resume()

    def _begin(self, start: str, end: str, universe: list[str]) -> None:
        assert self._spec is not None
        self._phase = "run"
        self.query_one("#bt-panes", ContentSwitcher).current = "bt-run"
        self.query_one("#phase-line", Static).update(
            Text("Loading Yahoo Finance data…", style=MUTED)
        )
        self._run(self._spec, start, end, universe)

    @on(OptionList.OptionSelected, "#bt-done-menu")
    def _after_done(self, event: OptionList.OptionSelected) -> None:
        # "Back to home" means home, however deep the stack got here.
        while not isinstance(self.app.screen, HomeScreen):
            self.app.pop_screen()

    # ---- the worker (everything below the UI runs off-thread) -------------

    @work(thread=True, exclusive=True)
    def _run(self, spec: FundSpec, start: str, end: str,
             universe: list[str]) -> None:
        app = self.app
        try:
            fund = Fund(spec, blind=True)
            end = min(end, completed_through())
            data, snapshot = replay_inputs(fund, universe, _date.fromisoformat(start), _date.fromisoformat(end))
            schedule = build_schedule(data, spec.benchmark, start, end, spec.rebalance)
            sessions, _, _, periods_per_year = replay_grid(spec, list(schedule.closes), data)
            app.call_from_thread(self._begin_replay, spec, len(sessions), periods_per_year)

            def tick(i: int, n: int, record: CycleRecord) -> None:
                app.call_from_thread(self._board_tick, record)

            def valuation(i: int, n: int, value: DailyValuation) -> None:
                app.call_from_thread(self._board_valuation, value)

            result = backtest_fund(fund, start, end, data, universe, on_cycle=tick, on_valuation=valuation)
            record_yahoo_input(result, snapshot)
            path = save_result(result)
            app.call_from_thread(self._finish, result, path)
        except Exception as exc:
            app.call_from_thread(self._fail, exc)

    def _begin_replay(self, spec: FundSpec, n_cycles: int, periods_per_year: float = 252) -> None:
        self._dates = []
        self._nav = []
        self._benchmark_nav = []
        self._n_cycles = n_cycles
        self._periods_per_year = periods_per_year
        self._tape = []
        self.query_one("#phase-line", Static).update(Text.assemble(
            ("Replaying the fund", f"bold {BRIGHT}"),
            ("  ·  Yahoo prices and next-session execution", MUTED),
        ))
        box_widget = self.query_one("#curve-box", Vertical)
        box_widget.border_title = "equity curve"
        box_widget.border_subtitle = (
            f"[{GREEN}]██[/] fund   [{CYAN}]──[/] {spec.benchmark}"
        )
        tape_box = self.query_one("#tape-box", Vertical)
        tape_box.border_title = "trades (newest first)"
        self.query_one("#stats", StatTiles).remove_class("hidden")
        box_widget.remove_class("hidden")
        tape_box.remove_class("hidden")

    def _board_tick(self, record: CycleRecord) -> None:
        for fill in record.fills:
            self._tape.append((record.execution_as_of or record.as_of, fill,
                               record.positions.get(fill.ticker, 0)))
        self.query_one("#tape", Static).update(tape_table(self._tape))

    def _board_valuation(self, value: DailyValuation) -> None:
        assert self._spec is not None
        self._dates.append(value.as_of)
        self._nav.append(value.nav)
        capital = self._spec.capital
        self._benchmark_nav.append(value.benchmark_nav)
        benchmark_curve = self._benchmark_nav
        metrics = performance_metrics(
            capital, self._dates, self._nav, benchmark_curve, [], periods_per_year=self._periods_per_year,
        )
        self._update_stats(value.nav, metrics.total_return_pct, metrics.benchmark_return_pct,
                           metrics.excess_return_pct, metrics.sharpe_ratio, metrics.max_drawdown_pct)
        curve_widget = self.query_one("#curve", Static)
        width = curve_widget.content_size.width or 80
        curve_widget.update(Group(*render_area_chart(
            self._nav, benchmark_curve, capital, min(width, 100))))
        self.query_one("#cycle-line", Static).update(Text(
            f"session {len(self._nav)}/{self._n_cycles} · {value.as_of}", style=MUTED))

    def _update_stats(self, nav: float, fund_return: float,
                      benchmark_return: float, excess: float,
                      sharpe: float, max_dd: float) -> None:
        """One row of running tallies, live during the replay and refreshed
        with the engine's authoritative numbers at the end."""
        assert self._spec is not None
        self.query_one("#stats", StatTiles).update(
            self._spec.benchmark, nav, fund_return, benchmark_return, excess, sharpe, max_dd)

    def _finish(self, result: FundBacktestResult, path: Path) -> None:
        self._phase = "done"
        m = result.metrics
        # The graph is the trophy: stay on the run pane, land the header and
        # receipt around it, and let the stat tiles carry the final numbers.
        self.query_one("#phase-line", Static).update(Text.assemble(
            ("BACKTEST RESULTS  ", f"bold {BRIGHT}"),
            (result.fund, f"bold {CYAN}"),
            (f"  {result.start} → {result.end} · {result.rebalance} "
             f"rebalance · {m.n_cycles} executed cycles · {m.n_orders} orders · "
             f"{m.annualized_return_pct:+.1%} annualized",
             MUTED),
        ))
        self._update_stats(
            result.nav[-1],
            m.total_return_pct, m.benchmark_return_pct,
            m.excess_return_pct, m.sharpe_ratio, m.max_drawdown_pct,
        )
        self.query_one("#result-summary", Static).update(
            Text.assemble(("✓ ", f"bold {GREEN}"),
                          ("Saved backtest record to ", TEXT),
                          (str(path), f"bold {BRIGHT}")))
        self.query_one("#result-summary", Static).remove_class("hidden")
        card = score(result.records)
        scorecard = self.query_one("#scorecard", Static)
        scorecard.update(Group(analyst_table(card), strategy_table(card)))
        scorecard.remove_class("hidden")
        menu = self.query_one("#bt-done-menu", OptionList)
        menu.remove_class("hidden")
        menu.focus()

    def _fail(self, exc: Exception) -> None:
        self._phase = "failed"
        self.query_one("#phase-line", Static).update(Text.assemble(
            ("✗ ", f"bold {RED}"),
            (f"{type(exc).__name__}: {exc}", RED),
        ))
        self.notify(str(exc), title="Backtest failed", severity="error")
