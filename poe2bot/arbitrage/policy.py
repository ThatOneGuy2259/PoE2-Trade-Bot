"""Alert damping for premium routes.

Hourly averaged ratios carry ~±15% noise, so: a route must qualify in 2
consecutive epochs before its first alert; an alerted route re-alerts only when
its profit improves >= 10 percentage points; pre-alert persistence resets on any
gap; an alerted baseline survives one missing cycle, two resets it. State is
in-memory — a restart delays (never duplicates) alerts.
"""
from __future__ import annotations

REALERT_PP = 10.0
PERSIST_EPOCHS = 2
RESET_AFTER_MISSING = 2


class AlertPolicy:
    def __init__(self):
        self._last_epoch: int | None = None
        self._streak: dict[frozenset, int] = {}       # consecutive qualifying epochs
        self._alerted_pct: dict[frozenset, float] = {}
        self._missing: dict[frozenset, int] = {}

    @property
    def last_epoch(self) -> int | None:
        return self._last_epoch

    def update(self, epoch: int, routes: list) -> list:
        if epoch == self._last_epoch:
            return []
        self._last_epoch = epoch
        present = {r.key: r for r in routes}
        # age out absentees — union, NOT concatenation: an alerted key lives in both
        # dicts and double-visiting it would double-count its missing cycles
        for key in set(self._streak) | set(self._alerted_pct):
            if key in present:
                continue
            # pre-alert routes: reset on any gap
            if key not in self._alerted_pct:
                self._streak.pop(key, None)
                self._missing.pop(key, None)
            # alerted routes: apply 2-miss tolerance
            else:
                self._missing[key] = self._missing.get(key, 0) + 1
                if self._missing[key] >= RESET_AFTER_MISSING:
                    self._streak.pop(key, None)
                    self._alerted_pct.pop(key, None)
                    self._missing.pop(key, None)
        out = []
        for key, r in present.items():
            self._missing.pop(key, None)
            self._streak[key] = self._streak.get(key, 0) + 1
            alerted = self._alerted_pct.get(key)
            if alerted is None:
                if self._streak[key] >= PERSIST_EPOCHS:
                    self._alerted_pct[key] = r.profit_pct
                    out.append(r)
            elif r.profit_pct - alerted >= REALERT_PP:
                self._alerted_pct[key] = r.profit_pct
                out.append(r)
        return out
