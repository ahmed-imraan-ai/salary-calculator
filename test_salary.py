"""Worked example with made-up figures. Run: python3 test_salary.py"""
from datetime import date

from salary import calc, connect, public_holidays, rm_leave_type, seed_leave_types, set_leave_type, set_settings

EXAMPLE = [("Basic Salary", 8000, "basic"), ("Daily Wage", 2400, "wage"), ("Housing", 1200, "allowance"),
           ("Transport", 480, "allowance"), ("Special", 3600, "allowance")]  # total 15,680


def setup():
    db = connect(":memory:")
    db.executemany("INSERT INTO component VALUES (?,?,?)", EXAMPLE)
    db.executemany("INSERT INTO holiday VALUES (?,?)", [("2026-11-03", "Victory Day"), ("2026-11-11", "Republic Day")])
    set_leave_type(db, "sick", 0, 1, 1, 30)        # example policy: sick leave keeps basic salary only
    set_leave_type(db, "official", 0, 0, 0, None)
    return db


def test_worked_example_nov_2026():
    db = setup()
    db.executemany("INSERT INTO leave VALUES (?,?,1)", [("2026-11-09", "sick"), ("2026-11-10", "sick"),
                   *[(f"2026-11-{d}", "official") for d in (15, 16, 17, 18)]])
    db.execute("INSERT INTO monthly VALUES ('2026-11', 12, 0, 0.5)")  # 12 h overtime, 30 min late
    db.execute("INSERT INTO deduction VALUES ('Bank Loan', 1000)")
    r = calc(db, 2026, 11)
    # default settings: period 21 Oct - 20 Nov: 31 days - 5 Fridays - 2 holidays = 24 payable days
    assert (r["start"], r["end"]) == ("2026-10-21", "2026-11-20")
    assert (r["days"], r["weekend_days"], r["holidays"], r["payable"]) == (31, 5, 2, 24), r
    # sick: (2400 + 1200 + 480 + 3600) / 24 = 320 a day, so 640 for 2 days; basic untouched
    assert [p for *_, p in r["rows"]] == [8000, 2200, 1100, 440, 3300], r["rows"]
    assert r["leave"] == [("sick", 2, 640), ("official", 4, 0)], r["leave"]
    # hourly = (8000 + 2400) / 24 / 8 = 54.1667
    assert r["ot"] == 812.50, r["ot"]           # 12 h x 1.25 x 54.1667
    assert r["late"] == 27.08, r["late"]        # 0.5 h x 54.1667
    assert r["pension_base"] == 7972.92          # basic 8000 - 27.08 late
    assert r["pension"] == 558.10, r["pension"]  # 7% of 7972.92
    assert r["gross"] == 15825.42, r["gross"]    # 15040 paid - 27.08 + 812.50
    assert r["net"] == 14267.32, r["net"]        # 15825.42 - 558.10 - 1000


def test_cap_overflow_is_unpaid():
    db = setup()
    db.executemany("INSERT INTO leave VALUES (?, 'sick', 1)", [(f"2026-01-{d:02d}",) for d in range(1, 30)])  # 29 used
    db.executemany("INSERT INTO leave VALUES (?, 'sick', 1)", [("2026-11-09",), ("2026-11-10",)])
    assert calc(db, 2026, 11)["leave"] == [("sick", 1, 320), ("unpaid", 1, round(15680 / 24, 2))]


def test_pay_period_boundaries():
    db = setup()
    db.executemany("INSERT INTO leave VALUES (?, 'unpaid', 1)", [("2026-10-21",), ("2026-11-20",), ("2026-11-21",)])
    assert [d for d, *_ in calc(db, 2026, 11)["leave_dates"]] == ["2026-10-21", "2026-11-20"]
    assert [d for d, *_ in calc(db, 2026, 12)["leave_dates"]] == ["2026-11-21"]
    jan = calc(db, 2027, 1)
    assert (jan["start"], jan["end"]) == ("2026-12-21", "2027-01-20") and jan["no_holidays"] == [2027]


def test_caps_reset_per_calendar_year_within_period():
    db = setup()  # Jan 2027 pay period spans 21 Dec 2026 - 20 Jan 2027
    db.executemany("INSERT INTO leave VALUES (?, 'sick', 1)", [(f"2026-01-{d:02d}",) for d in range(1, 31)])  # cap used
    db.executemany("INSERT INTO leave VALUES (?, 'sick', 1)", [("2026-12-22",), ("2027-01-05",)])
    # 22 Dec is over 2026's sick cap -> unpaid; 5 Jan is fresh 2027 sick leave
    assert {t: n for t, n, _ in calc(db, 2027, 1)["leave"]} == {"unpaid": 1, "sick": 1}


def test_leave_on_friday_ignored():
    db = setup()
    db.execute("INSERT INTO leave VALUES ('2026-11-06', 'unpaid', 1)")  # Friday
    assert calc(db, 2026, 11)["gross"] == 15680


def test_leave_policy_is_configurable():
    db = setup()
    set_leave_type(db, "study", 0, 0, 0.25, 5)    # new type: 25% of allowances deducted
    db.execute("INSERT INTO leave VALUES ('2026-11-09', 'study', 1)")
    assert calc(db, 2026, 11)["leave"] == [("study", 1, 55.0)]  # allowances 5280 / 24 x 25%
    for bad in (lambda: set_leave_type(db, "x", 1.5), lambda: rm_leave_type(db, "unpaid"),
                lambda: rm_leave_type(db, "study")):  # >100%, protected type, type still in use
        try:
            bad()
        except ValueError:
            continue
        raise AssertionError("expected ValueError")
    rm_leave_type(db, "paternity")
    seed_leave_types(db)  # defaults only fill an empty table, so removals stick
    assert not db.execute("SELECT 1 FROM leave_type WHERE name = 'paternity'").fetchone()


def test_settings_are_configurable():
    db = setup()
    set_settings(db, weekend="5,6", period_end_day=0, hours_per_day=7.5, ot_normal=1.5, pension_rate=0.1,
                 pension_basis="basic,wage", currency="USD", week_start=0)
    db.execute("INSERT INTO monthly VALUES ('2026-11', 2, 0, 0)")
    r = calc(db, 2026, 11)
    # calendar month Nov 2026: 30 days - 9 Sat/Sun - 2 holidays (Tue, Wed) = 19 payable days
    assert (r["start"], r["end"], r["weekend_days"], r["payable"]) == ("2026-11-01", "2026-11-30", 9, 19), r
    assert r["ot"] == 218.95                          # 2 h x 1.5 x (10400 / 19 / 7.5)
    assert (r["pension_base"], r["pension"]) == (10400, 1040)  # 10% of basic + wage
    assert (r["settings"]["currency"], r["settings"]["week_start"]) == ("USD", 0)
    for bad in ({"weekend": "0,1,2,3,4,5,6"}, {"week_start": 7}, {"period_end_day": 28}, {"hours_per_day": 0},
                {"pension_basis": "bonus"}, {"nope": 1}):
        try:
            set_settings(db, **bad)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {bad}")


def test_public_holidays():
    h = dict(public_holidays(2026))
    assert h[date(2026, 11, 3)] == "Victory Day" and len(h) == 15, h
    eid = next(d for d, n in h.items() if n == "Eid al-Fitr")
    assert abs((eid - date(2026, 3, 20)).days) <= 1, eid  # actual Eid al-Fitr 2026


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
    print("ok")
