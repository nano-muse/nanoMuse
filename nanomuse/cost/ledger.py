"""Cost ledger v1: what each task, device and model cost, in one place.

Each model used in a task has one ledger entry: who ran it (task),
where it ran (device), what ran it (model), and what it cost.
Costs come from a price table of per-million-token rates, so a ledger
built from fixtures is exactly reproducible.  Three views aggregate
the same entries three ways, and a monthly budget raises one alert
record when spending reaches its threshold.  The alert is a record,
not a block: the ledger reports, it never refuses work.

No vendor bill is read here.  The entries themselves are real:
``nanomuse.cost.recording`` feeds this ledger from finished runs and
``nanomuse.cost.store`` persists it.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any


def format_usd(value: float) -> str:
    """Keep fractional cents visible in budget alerts and refusals."""
    return f"{Decimal(str(value)):f} USD"


@dataclass(frozen=True)
class PriceEntry:
    """Per-million-token rates for one model, in USD."""

    model: str
    input_per_million: float
    output_per_million: float

    def cost(self, input_tokens: int, output_tokens: int) -> float:
        incoming = input_tokens * Decimal(str(self.input_per_million))
        outgoing = output_tokens * Decimal(str(self.output_per_million))
        return float((incoming + outgoing) / 1_000_000)


@dataclass(frozen=True)
class LedgerEntry:
    task_id: str
    device_id: str
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    month: str  # "YYYY-MM"


@dataclass(frozen=True)
class BudgetAlert:
    month: str
    threshold_usd: float
    spent_usd: float
    message: str


class CostLedger:
    """Append-only entries plus three aggregation views and a budget."""

    def __init__(
        self,
        prices: dict[str, PriceEntry] | None = None,
        monthly_budget_usd: float | None = None,
    ) -> None:
        self._prices = prices or {}
        self.monthly_budget_usd = monthly_budget_usd
        self._reset()

    def _reset(self) -> None:
        self._entries: list[LedgerEntry] = []
        self._alerts: list[BudgetAlert] = []
        self._monthly: dict[str, Decimal] = {}
        self._alerted_months: set[str] = set()

    @property
    def entries(self) -> list[LedgerEntry]:
        return self._entries.copy()

    @property
    def alerts(self) -> list[BudgetAlert]:
        return self._alerts.copy()

    def record(
        self,
        *,
        task_id: str,
        device_id: str,
        model: str,
        input_tokens: int,
        output_tokens: int,
        month: str,
    ) -> LedgerEntry:
        price = self._prices.get(model)
        cost = price.cost(input_tokens, output_tokens) if price else 0.0
        entry = LedgerEntry(
            task_id=task_id,
            device_id=device_id,
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=cost,
            month=month,
        )
        self._append(entry)
        return entry

    def _append(self, entry: LedgerEntry) -> None:
        self._entries.append(entry)
        # Accumulate the decimal amounts in the JSON rows. Replaying a month
        # then takes one pass and uses the same threshold as a live writer.
        previous = self._monthly.get(entry.month, Decimal(0))
        self._monthly[entry.month] = previous + Decimal(str(entry.cost_usd))
        self._check_budget(entry.month)

    def by_task(self) -> dict[str, float]:
        return self._sum_by("task_id")

    def by_device(self) -> dict[str, float]:
        return self._sum_by("device_id")

    def by_model(self) -> dict[str, float]:
        return self._sum_by("model")

    def _sum_by(self, key: str) -> dict[str, float]:
        totals: dict[str, Decimal] = {}
        for entry in self.entries:
            group = getattr(entry, key)
            totals[group] = totals.get(group, Decimal(0)) + Decimal(str(entry.cost_usd))
        return {group: float(total) for group, total in totals.items()}

    def month_total(self, month: str) -> float:
        return float(self._monthly.get(month, 0))

    def _check_budget(self, month: str) -> None:
        if self.monthly_budget_usd is None or month in self._alerted_months:
            return
        spent = float(self._monthly[month])
        if spent >= self.monthly_budget_usd:
            self._alerted_months.add(month)
            self._alerts.append(
                BudgetAlert(
                    month=month,
                    threshold_usd=self.monthly_budget_usd,
                    spent_usd=spent,
                    message=(
                        f"monthly spend {format_usd(spent)} reached the "
                        f"{format_usd(self.monthly_budget_usd)} budget for {month}"
                    ),
                )
            )

    def to_rows(self) -> list[dict[str, Any]]:
        return [field_row(e) for e in self.entries]


def field_row(entry: LedgerEntry) -> dict[str, Any]:
    return {
        "task_id": entry.task_id,
        "device_id": entry.device_id,
        "model": entry.model,
        "input_tokens": entry.input_tokens,
        "output_tokens": entry.output_tokens,
        "cost_usd": entry.cost_usd,
        "month": entry.month,
    }
