"""The CLI: configuration preflight, the backtest command, and the paper flow."""

import json
import sys
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml

from hedge_fund import paths, run
from hedge_fund.data import sessions
from hedge_fund.fund import custom_strategy, FundSpec


@pytest.fixture
def offline(tmp_path, monkeypatch):
    """No credentials, no HTTP, user dirs under tmp, fakes for the engine."""
    from hedge_fund.backtesting.test_fund import FakeAnalyst, FakeDataClient
    from hedge_fund.fund import Fund
    import importlib
    tick_module = importlib.import_module("hedge_fund.paper.tick")

    class OfflineClient(FakeDataClient):
        def __init__(self):
            super().__init__({ticker: {"2025-01-06": 100, "2025-01-07": 100, "2025-01-08": 110, "2025-01-13": 110}
                              for ticker in ("AAPL", "MSFT", "SPY")})
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    def build_fund(spec, blind=False):
        return Fund(spec, models={s.name: [FakeAnalyst(m.name, {"AAPL": .8, "MSFT": -.6}) for m in s.models]
                                  for s in spec.strategies})

    monkeypatch.setattr(run, "apply_credentials", lambda: None)
    monkeypatch.setattr(run, "ensure_mandates_dir", lambda: tmp_path)
    monkeypatch.setattr(run, "Fund", build_fund)
    monkeypatch.setattr(tick_module, "Fund", build_fund)
    monkeypatch.setattr(run, "cached_yahoo_data", lambda **kwargs: OfflineClient())
    monkeypatch.setattr(run, "replay_inputs", lambda *args, **kwargs: (OfflineClient(), None))
    monkeypatch.setattr(run, "PAPER_DIR", tmp_path / "paper")
    monkeypatch.setattr(paths, "RESEARCH_DIR", tmp_path / "research")

    def set_today(day):
        y, m, d = map(int, day.split("-"))
        class Clock:
            @staticmethod
            def now(tz):
                return datetime(y, m, d, 12, tzinfo=tz)
        monkeypatch.setattr(sessions, "datetime", Clock)
    set_today("2025-01-14")
    return set_today


def _mandate(tmp_path, mode="long_short", name="mixed", models=("momentum", "market_analyst")):
    spec = FundSpec(schema_version=2, name=name, strategies=[custom_strategy(list(models))],
                    risk={"max_position_pct": .25, "max_gross_exposure": 1})
    spec.strategies[0].blend.mode = mode
    path = tmp_path / f"{name}.yaml"
    path.write_text(yaml.safe_dump(spec.model_dump()))
    return path


def _main(monkeypatch, *argv):
    monkeypatch.setattr(sys, "argv", ["aihf", *argv])
    run.main()


@pytest.mark.parametrize("command", ["backtest", "create"])
@pytest.mark.parametrize("unversioned", [False, True])
def test_cli_rejects_invalid_configuration_before_clients(tmp_path, monkeypatch, capsys, command, unversioned):
    spec = FundSpec(schema_version=2, name="mixed", strategies=[custom_strategy(["buffett", "druckenmiller"])],
                    risk={"max_position_pct": .25, "max_gross_exposure": 1})
    data = spec.model_dump()
    if unversioned:
        data.pop("schema_version")
    else:
        data["strategies"][0]["blend"]["mode"] = "invalid"
    path = tmp_path / "fund.yaml"
    path.write_text(yaml.safe_dump(data))
    original = path.read_bytes()
    forbidden = Mock(side_effect=AssertionError("external activity"))
    monkeypatch.setattr(run, "apply_credentials", lambda: None)
    monkeypatch.setattr(run, "ensure_mandates_dir", lambda: tmp_path)
    monkeypatch.setattr(run, "Fund", forbidden)
    monkeypatch.setattr(run, "replay_inputs", forbidden)
    monkeypatch.setattr(run, "deploy", forbidden)
    monkeypatch.setattr(run, "PAPER_DIR", tmp_path / "paper")
    argv = (["backtest", str(path), "--universe", "AAPL"] if command == "backtest"
            else ["paper", "create", "alpha", "--mandate", str(path), "--universe", "AAPL"])
    with pytest.raises(SystemExit) as exc:
        _main(monkeypatch, *argv)
    assert exc.value.code == 2
    assert forbidden.call_count == 0
    output = capsys.readouterr()
    assert output.out == ""
    assert ("older format" if unversioned else "blend.mode") in output.err
    assert path.read_bytes() == original
    assert not (tmp_path / "paper").exists()


def test_no_arguments_launches_the_app(monkeypatch):
    launched = Mock()
    monkeypatch.setattr(run, "apply_credentials", lambda: None)
    monkeypatch.setattr(run, "ensure_mandates_dir", lambda: None)
    monkeypatch.setitem(sys.modules, "hedge_fund.tui.app", Mock(HedgeFundApp=lambda: launched))
    _main(monkeypatch)
    launched.run.assert_called_once()


def test_yahoo_cli_downloads_once_and_replays_offline(tmp_path, monkeypatch, capsys):
    import pandas as pd
    import yfinance as yf

    index = pd.bdate_range("2024-11-16", "2025-01-10", tz="America/New_York")
    close = pd.Series(range(100, 100 + len(index)), index=index, dtype=float)
    history = pd.DataFrame({
        "Open": close, "High": close + 1, "Low": close - 1,
        "Close": close, "Volume": 100, "Stock Splits": 0,
    })
    downloads = []

    def ticker(symbol):
        downloads.append(symbol)
        return Mock(history=Mock(return_value=history))

    monkeypatch.setattr(yf, "Ticker", ticker)
    monkeypatch.delenv("FINANCIAL_DATASETS_API_KEY", raising=False)
    monkeypatch.setattr(run, "ensure_mandates_dir", lambda: tmp_path)
    monkeypatch.setattr(run, "apply_credentials", lambda: None)
    monkeypatch.setattr(paths, "RESEARCH_DIR", tmp_path / "research")
    snapshot, online, offline = (tmp_path / file for file in ("prices.json", "online.json", "offline.json"))
    mandate = Path(run.__file__).parent / "fund" / "momentum.yaml"
    args = ("backtest", str(mandate), "--data-source", "yfinance", "--universe", "AAPL",
            "--start", "2025-01-02", "--end", "2025-01-10", "--price-snapshot", str(snapshot))
    _main(monkeypatch, *args, "--out", str(online))
    assert downloads == ["AAPL", "SPY"]
    result = json.loads(online.read_text())
    assert result["data_provenance"]["source"] == "yfinance"
    assert result["metrics"]["n_orders"] > 0
    assert result["records"][0]["executed"] is None
    assert result["records"][1]["executed"]["execution_as_of"] == "2025-01-03"

    monkeypatch.setattr(yf, "Ticker", Mock(side_effect=AssertionError("network accessed in offline mode")))
    _main(monkeypatch, *args, "--offline", "--out", str(offline))
    assert offline.read_bytes() == online.read_bytes()
    assert capsys.readouterr().out


def test_yahoo_cli_rejects_fundamental_mandate_before_client_creation(monkeypatch, tmp_path, capsys):
    mandate = _mandate(tmp_path, models=("buffett",))
    monkeypatch.setattr(run, "ensure_mandates_dir", lambda: tmp_path)
    monkeypatch.setattr(run, "apply_credentials", lambda: None)
    monkeypatch.setattr(run, "Fund", Mock(side_effect=AssertionError("LLM client accessed")))
    with pytest.raises(SystemExit) as exc:
        _main(monkeypatch, "backtest", str(mandate), "--data-source", "yfinance", "--universe", "AAPL")
    assert exc.value.code == 2
    assert "Yahoo historical replay cannot run buffett" in capsys.readouterr().err


def test_current_buffett_analysis_uses_yahoo_and_deepseek(monkeypatch, tmp_path, capsys):
    import pandas as pd
    from langchain_core.messages import AIMessage
    from hedge_fund.llm import PromptCache
    from hedge_fund.signals import llm_agent

    period = pd.Timestamp("2025-09-30")
    instruments = Mock()
    instruments.get_income_stmt.return_value = pd.DataFrame({period: {"TotalRevenue": 100, "NetIncome": 20}})
    instruments.get_balance_sheet.return_value = pd.DataFrame({period: {"TotalDebt": 12}})
    instruments.get_cash_flow.return_value = pd.DataFrame({period: {"FreeCashFlow": 15}})
    instruments.get_info.return_value = {"financialCurrency": "USD", "trailingPE": 19}
    ticker = Mock(return_value=instruments)
    monkeypatch.setattr("yfinance.Ticker", ticker)
    chat = Mock()
    chat.invoke.return_value = AIMessage(content='{"signal":"bullish","confidence":70,"reasoning":"Positive free cash flow."}')
    constructor = Mock(return_value=chat)
    monkeypatch.setattr("langchain_deepseek.ChatDeepSeek", constructor)
    monkeypatch.setattr(llm_agent, "PromptCache", lambda: PromptCache(tmp_path / "prompts"))
    monkeypatch.setattr(run, "apply_credentials", lambda: None)
    monkeypatch.setattr(run, "ensure_mandates_dir", lambda: tmp_path)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake-key")
    monkeypatch.delenv("FINANCIAL_DATASETS_API_KEY", raising=False)

    _main(monkeypatch, "--model", "deepseek-flash", "analyze", "AAPL", "--agent", "buffett")
    signal = json.loads(capsys.readouterr().out)
    assert signal["value"] == .7 and signal["metadata"]["source"] == "yfinance"
    ticker.assert_called_once_with("AAPL")
    assert constructor.call_args.kwargs["model"] == "deepseek-flash"
    messages = chat.invoke.call_args.args[0]
    assert "Fiscal quarter ending 2025-09-30" in messages[1][1]
    assert "Publication dates are unavailable" in messages[1][1]


@pytest.mark.parametrize("mode", ["long_only", "long_short", "dollar_neutral"])
def test_backtest_prints_json_and_files_a_research_copy(tmp_path, monkeypatch, capsys, offline, mode):
    path = _mandate(tmp_path, mode)
    _main(monkeypatch, "backtest", str(path), "--universe", "AAPL,MSFT", "--start", "2025-01-06", "--end", "2025-01-13")
    output = capsys.readouterr()
    result = json.loads(output.out)
    assert result["dates"] == ["2025-01-06", "2025-01-07", "2025-01-08", "2025-01-13"]
    # Monday decides, Tuesday executes; the next Monday decides again.
    assert [r["executed"] is not None for r in result["records"]] == [False, True, False, False]
    assert result["records"][-1]["decision"] is not None
    cycle = result["records"][1]["executed"]
    assert cycle["positions"]["AAPL"] > 0
    assert (cycle["positions"].get("MSFT", 0) < 0) == (mode != "long_only")
    if mode == "dollar_neutral":
        assert sum(cycle["final_weights"].values()) == pytest.approx(0)
    assert "1 rebalances" in output.err and "sessions" in output.err
    saved = list((tmp_path / "research").glob("mixed-2025-01-06-2025-01-13-*.json"))
    assert len(saved) == 1 and json.loads(saved[0].read_text()) == result
    assert not (tmp_path / "paper").exists()  # research never touches the paper funds


def test_backtest_defaults_end_to_the_latest_completed_session(tmp_path, monkeypatch, capsys, offline):
    path = _mandate(tmp_path)
    _main(monkeypatch, "backtest", str(path), "--universe", "AAPL", "--start", "2025-01-06")
    result = json.loads(capsys.readouterr().out)
    assert result["end"] == "2025-01-13"


def test_paper_flow_create_tick_status_halt_resume(tmp_path, monkeypatch, capsys, offline):
    set_today = offline
    path = _mandate(tmp_path)

    set_today("2025-01-07")  # deployed Tuesday morning: Monday 01-06 is the latest close
    _main(monkeypatch, "paper", "create", "alpha", "--mandate", str(path), "--universe", "AAPL, MSFT")
    err = capsys.readouterr().err
    assert "alpha" in err and "deployed" in err
    with pytest.raises(SystemExit):
        _main(monkeypatch, "paper", "create", "alpha", "--mandate", str(path), "--universe", "AAPL")
    assert "already exists" in capsys.readouterr().err

    _main(monkeypatch, "paper", "list")
    listed = capsys.readouterr().out
    assert "alpha" in listed and "not started" in listed

    _main(monkeypatch, "paper", "tick", "alpha")
    output = capsys.readouterr()
    record = json.loads(output.out)
    assert record["session"] == "2025-01-06" and record["decision"] is not None and record["executed"] is None
    assert "decided on" in output.err and "executes next close" in output.err

    with pytest.raises(SystemExit) as exc:
        _main(monkeypatch, "paper", "tick", "alpha")  # nothing new has closed
    assert exc.value.code == 1
    assert "no completed SPY session after 2025-01-06" in capsys.readouterr().err

    set_today("2025-01-08")
    _main(monkeypatch, "paper", "tick", "alpha")
    output = capsys.readouterr()
    record = json.loads(output.out)
    assert record["session"] == "2025-01-07" and record["executed"]["positions"]["AAPL"] > 0
    assert "executed" in output.err

    _main(monkeypatch, "paper", "status", "alpha")
    status = capsys.readouterr().out
    assert "alpha" in status and "2 sessions" in status and "last 2025-01-07" in status
    assert "AAPL:" in status and "book:" in status and "HALTED" not in status

    _main(monkeypatch, "paper", "halt", "alpha", "--reason", "operator review")
    _main(monkeypatch, "paper", "status", "alpha")
    assert "HALTED: operator review" in capsys.readouterr().out
    set_today("2025-01-09")
    with pytest.raises(SystemExit) as exc:
        _main(monkeypatch, "paper", "tick", "alpha")
    assert exc.value.code == 1 and "halted" in capsys.readouterr().err

    _main(monkeypatch, "paper", "resume", "alpha")
    _main(monkeypatch, "paper", "tick", "alpha")
    assert json.loads(capsys.readouterr().out)["session"] == "2025-01-08"
    _main(monkeypatch, "paper", "list")
    assert "3 sessions" in capsys.readouterr().out

    with pytest.raises(SystemExit) as exc:
        _main(monkeypatch, "paper", "status", "nobody")
    assert exc.value.code == 2 and "no paper fund named 'nobody'" in capsys.readouterr().err


def test_paper_minute_fund_is_run_not_ticked(tmp_path, monkeypatch, capsys, offline):
    import os
    from hedge_fund.paper import PID_FILE
    spec = FundSpec(schema_version=2, name="bars", strategies=[custom_strategy(["momentum"])],
                    risk={"max_position_pct": .25, "max_gross_exposure": 1},
                    rebalance="minute", interval=0.5, window={"start": "09:30", "end": "12:00"})
    path = tmp_path / "bars.yaml"
    path.write_text(yaml.safe_dump(spec.model_dump()))

    _main(monkeypatch, "paper", "create", "fast", "--mandate", str(path), "--universe", "AAPL")
    err = capsys.readouterr().err
    assert "every 30s" in err and "aihf paper run fast" in err and "09:30–12:00 ET" in err

    with pytest.raises(SystemExit) as exc:
        _main(monkeypatch, "paper", "tick", "fast")
    assert exc.value.code == 1 and "aihf paper run fast" in capsys.readouterr().err

    _main(monkeypatch, "paper", "stop", "fast")
    assert "not running" in capsys.readouterr().err
    _main(monkeypatch, "paper", "list")
    listed = capsys.readouterr().out
    assert "every 30s" in listed and "running" not in listed

    # `run` is the serve loop; stand in for it and check the wiring around it.
    seen = {}
    def fake_serve(directory, data, *, on_record, on_event):
        seen["pid"] = directory / PID_FILE
        on_event("gap", {"from": None, "to": "2025-01-07T09:30:00", "bars_skipped": 3})
    monkeypatch.setattr(run, "serve", fake_serve)
    _main(monkeypatch, "paper", "run", "fast")
    err = capsys.readouterr().err
    assert "fast" in err and "every 30s" in err and "gap start → 2025-01-07T09:30:00  3 bars skipped" in err
    assert "stopped" in err

    (seen["pid"]).write_text(str(os.getpid()))
    _main(monkeypatch, "paper", "list")
    assert "running" in capsys.readouterr().out
    monkeypatch.setattr(run, "stop_runner", lambda directory: True)
    _main(monkeypatch, "paper", "stop", "fast")
    assert "asked to stop" in capsys.readouterr().err
