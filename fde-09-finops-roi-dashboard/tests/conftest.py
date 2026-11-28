import math
from datetime import date, timedelta
from pathlib import Path

import pytest

from finops_roi.pricing import PriceBook
from finops_roi.store import connect

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def prices():
    return PriceBook(ROOT / "config" / "prices.json")


@pytest.fixture
def db():
    d = connect(":memory:")
    yield d
    d.close()


def tiny_company(db, effect=0.20, trend=0.03):
    """4 teams × 2 people, 8 weeks. Teams C, D adopt in week 4. No noise, so the true
    effect is exactly recoverable. Everyone speeds up by `trend` per week."""
    db.execute("INSERT INTO departments VALUES ('Ops', '60.00', 'case', 'Case time')")
    adopt = {"A": None, "B": None, "C": date(2026, 2, 2), "D": date(2026, 2, 2)}
    base = {"A": 20.0, "B": 26.0, "C": 23.0, "D": 30.0}
    start = date(2026, 1, 5)
    rows = []
    for team, when in adopt.items():
        db.execute("INSERT INTO rollouts VALUES (?, 'Ops', ?)", (f"T{team}", when.isoformat() if when else None))
        for p in range(2):
            uid = f"{team}{p}"
            db.execute("INSERT INTO directory VALUES (?, ?, 'Ops', '2026-01-01', '9999-12-31')", (uid, f"T{team}"))
            for i in range(56):
                day = start + timedelta(days=i)
                if day.weekday() >= 5:
                    continue
                week = i // 7
                treated = when is not None and day >= when
                minutes = base[team] * math.exp(-trend * week) * ((1 - effect) if treated else 1)
                for k in range(3):
                    rows.append((f"{uid}-{i}-{k}", uid, day.isoformat(), minutes, int(treated)))
    db.executemany("INSERT INTO tasks VALUES (?,?,?,?,?)", rows)
    db.commit()
