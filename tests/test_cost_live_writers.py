"""Two live writers, one monthly budget: a CLI and a server sharing a ledger file."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pytest

from nanomuse.cost.gate import CostGateBlocked, MonthlyBudgetGate
from nanomuse.cost.ledger import PriceEntry
from nanomuse.cost.store import PersistentCostLedger

PRICES = {"mock": PriceEntry("mock", 2.0, 8.0)}
MONTH = "2026-12"


def writer(path: Path, budget: float = 10.0) -> PersistentCostLedger:
    return PersistentCostLedger(path, prices=PRICES, monthly_budget_usd=budget)


def spend(ledger: PersistentCostLedger, task_id: str, usd_tokens: int) -> None:
    # input at 2 USD per million: usd_tokens million tokens costs 2x USD
    ledger.record(
        task_id=task_id,
        device_id="test",
        model="mock",
        input_tokens=usd_tokens * 1_000_000,
        output_tokens=0,
        month=MONTH,
    )


def test_two_live_writers_see_each_others_costs(tmp_path: Path) -> None:
    path = tmp_path / "cost_ledger.jsonl"
    cli = writer(path)
    server = writer(path)

    spend(cli, "cli-task", 2)  # 4 USD
    assert server.month_total(MONTH) == pytest.approx(4.0)

    spend(server, "server-task", 1)  # 2 USD
    assert cli.month_total(MONTH) == pytest.approx(6.0)
    assert server.month_total(MONTH) == pytest.approx(6.0)
    assert len(cli.entries) == 2
    assert len(server.entries) == 2


def test_one_writers_spend_trips_the_other_writers_hard_gate(tmp_path: Path) -> None:
    path = tmp_path / "cost_ledger.jsonl"
    cli = writer(path, budget=10.0)
    server = writer(path, budget=10.0)
    gate = MonthlyBudgetGate(server, mode="hard")

    spend(server, "server-task", 2)  # 4 USD, under budget
    gate.check_before_task(MONTH)

    spend(cli, "cli-task", 3)  # 6 USD more: the month is now at the budget
    with pytest.raises(CostGateBlocked):
        gate.check_before_task(MONTH)


def test_interleaved_writers_neither_lose_nor_double_entries(tmp_path: Path) -> None:
    path = tmp_path / "cost_ledger.jsonl"
    writers = [writer(path, budget=1000.0) for _ in range(3)]
    for round_no in range(5):
        for index, ledger in enumerate(writers):
            spend(ledger, f"task-{index}-{round_no}", 1)  # 2 USD each

    for ledger in writers:
        assert ledger.month_total(MONTH) == pytest.approx(30.0)
        assert len(ledger.entries) == 15
    reopened = writer(path, budget=1000.0)
    assert reopened.month_total(MONTH) == pytest.approx(30.0)
    assert len(reopened.entries) == 15


def test_interrupted_append_cannot_swallow_the_next_charge(tmp_path: Path) -> None:
    path = tmp_path / "cost_ledger.jsonl"
    first = writer(path, budget=5.0)
    second = writer(path, budget=5.0)
    spend(first, "before", 1)
    with path.open("ab") as handle:
        handle.write(b'{"task_id":"unfinished')
    assert second.month_total(MONTH) == 2.0
    spend(second, "after", 2)

    for ledger in (first, second, writer(path, budget=5.0)):
        assert ledger.month_total(MONTH) == 6.0
        assert ledger.by_task() == {"before": 2.0, "after": 4.0}
        assert ledger.skipped_lines == 1
        with pytest.raises(CostGateBlocked):
            MonthlyBudgetGate(ledger, mode="hard").check_before_task(MONTH)


def test_complete_last_charge_without_newline_still_counts(tmp_path: Path) -> None:
    path = tmp_path / "cost_ledger.jsonl"
    spend(writer(path), "last", 1)
    path.write_bytes(path.read_bytes().rstrip(b"\r\n"))
    ledger = writer(path, budget=2.0)
    with pytest.raises(CostGateBlocked):
        MonthlyBudgetGate(ledger, mode="hard").check_before_task(MONTH)
    spend(ledger, "next", 1)
    assert writer(path).by_task() == {"last": 2.0, "next": 2.0}


def test_small_charges_reach_the_same_threshold_after_replay(tmp_path: Path) -> None:
    path = tmp_path / "cost_ledger.jsonl"
    prices = {"mock": PriceEntry("mock", 0.1, 0)}
    budget = 0.0000016
    first = PersistentCostLedger(path, prices=prices, monthly_budget_usd=budget)
    second = PersistentCostLedger(path, prices=prices, monthly_budget_usd=budget)
    for ledger in (first, second, first, second):
        ledger.record(
            task_id="tiny",
            device_id="test",
            model="mock",
            input_tokens=4,
            output_tokens=0,
            month=MONTH,
        )

    for ledger in (first, second, writer(path, budget=budget)):
        assert ledger.month_total(MONTH) == budget
        assert ledger.by_task() == {"tiny": budget}
        assert len(ledger.alerts) == 1
        assert "0.0000016 USD" in ledger.alerts[0].message
        with pytest.raises(CostGateBlocked, match=r"0\.0000016 USD"):
            MonthlyBudgetGate(ledger, mode="hard").check_before_task(MONTH)


def test_each_view_picks_up_new_charges_without_reading_the_month_first(tmp_path: Path) -> None:
    path = tmp_path / "cost_ledger.jsonl"
    cli, server = writer(path), writer(path)
    gate = MonthlyBudgetGate(server, mode="warn")
    spend(cli, "first", 1)
    assert server.by_task() == {"first": 2.0}
    spend(cli, "second", 1)
    assert server.by_device() == {"test": 4.0}
    spend(cli, "third", 1)
    assert server.by_model() == {"mock": 6.0}
    spend(cli, "fourth", 1)
    assert server.to_rows() == cli.to_rows()
    assert gate.pending_alert(MONTH) is None
    spend(cli, "fifth", 1)
    assert gate.pending_alert(MONTH) is not None
    spend(cli, "sixth", 1)
    assert server.entries == cli.entries
    assert server.alerts == cli.alerts


def test_failed_append_does_not_charge_the_writer(tmp_path: Path) -> None:
    path = tmp_path / "cost_ledger.jsonl"
    ledger = writer(path, budget=2.0)
    with patch.object(Path, "open", side_effect=OSError("disk full")), pytest.raises(OSError):
        spend(ledger, "failed", 1)
    assert ledger.month_total(MONTH) == 0
    assert ledger.alerts == []
    spend(ledger, "retry", 1)
    assert ledger.by_task() == writer(path).by_task() == {"retry": 2.0}


def test_concurrent_calls_on_two_instances_share_one_ledger(tmp_path: Path) -> None:
    path = tmp_path / "cost_ledger.jsonl"
    writers = [writer(path), writer(path)]
    tasks = [f"task-{n}" for n in range(20)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(spend, writers[i % 2], task, 1) for i, task in enumerate(tasks)]
        for future in futures:
            future.result()
    for ledger in (*writers, writer(path)):
        assert ledger.by_task() == dict.fromkeys(tasks, 2.0)
        assert ledger.month_total(MONTH) == 40.0
        assert len(ledger.alerts) == 1
