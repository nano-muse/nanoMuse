"""Two live writers, one monthly budget: a CLI and a server sharing a ledger file."""

from __future__ import annotations

from pathlib import Path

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
