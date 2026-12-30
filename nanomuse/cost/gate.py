"""The monthly budget gate: off, warn, or hard.

The ledger has always reported spending and raised an alert record at
the budget line; it never refused work.  This gate is the step added
on top, in three modes the person chooses:

- ``off``: no gate.  The ledger still records.
- ``warn``: the alert is available through :meth:`pending_alert`
  and work continues.
- ``hard``: once the month's recorded spend reaches the budget, a new
  task is refused before it starts, with :class:`CostGateBlocked`.
  The refusal is a budget fact, not a judgement: the message names the
  month, the budget and the spend. The Python API's :meth:`override_once`
  allows one over-budget task. The apps do not expose that control.

The gate reads the ledger, so it only knows about recorded spend.
With no monthly budget set there is nothing to gate on, in any mode.
"""

from __future__ import annotations

import time
from typing import Literal

from nanomuse.cost.ledger import CostLedger, format_usd

GateMode = Literal["off", "warn", "hard"]
GATE_MODES: tuple[str, ...] = ("off", "warn", "hard")


class CostGateBlocked(RuntimeError):
    """Raised in hard mode when a task would start over the monthly budget."""

    def __init__(self, month: str, budget_usd: float, spent_usd: float) -> None:
        self.month = month
        self.budget_usd = budget_usd
        self.spent_usd = spent_usd
        super().__init__(
            f"monthly budget reached: {format_usd(spent_usd)} spent in {month} "
            f"against a {format_usd(budget_usd)} budget; the cost gate is set to hard, "
            "so new tasks are refused"
        )


def current_month(now: float | None = None) -> str:
    """The local ``YYYY-MM`` a timestamp belongs to."""
    return time.strftime("%Y-%m", time.localtime(time.time() if now is None else now))


class MonthlyBudgetGate:
    """Checks one ledger's month totals against its budget, per the mode."""

    def __init__(self, ledger: CostLedger, mode: GateMode = "off") -> None:
        if mode not in GATE_MODES:
            raise ValueError(f"unknown cost gate mode: {mode!r} (expected one of {GATE_MODES})")
        self.ledger = ledger
        self.mode: GateMode = mode
        self._override_armed = False

    @property
    def budget_usd(self) -> float | None:
        return self.ledger.monthly_budget_usd or None

    def over_budget(self, month: str) -> bool:
        budget = self.budget_usd
        return budget is not None and self.ledger.month_total(month) >= budget

    def override_once(self) -> None:
        """Let the next hard-mode check pass, exactly once."""
        self._override_armed = True

    def check_before_task(self, month: str | None = None) -> None:
        """Refuse a new task in hard mode when the month is over budget.

        Warn and off modes never raise here; warn mode's signal is the
        ledger's alert record, read through :meth:`pending_alert`.
        """
        budget = self.budget_usd
        if self.mode != "hard" or budget is None:
            return
        month = month or current_month()
        spent = self.ledger.month_total(month)
        if spent < budget:
            return
        if self._override_armed:
            self._override_armed = False
            return
        raise CostGateBlocked(month, budget, spent)

    def pending_alert(self, month: str | None = None) -> str | None:
        """The alert message for ``month`` when warn mode should surface one."""
        if self.mode != "warn":
            return None
        month = month or current_month()
        for alert in self.ledger.alerts:
            if alert.month == month:
                return alert.message
        return None
