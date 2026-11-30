#!/usr/bin/env python3
"""Salary Calculator: monthly pay estimate with leave, overtime, lateness, pension and deductions.

Pay month M covers the day after the end day in M-1 to the end day in M (default 21st to 20th).
Payable days = days in the period - weekend days - public holidays.
Pay rules (weekend, week start, hours, overtime, pension, pay period, currency) live in the setting table,
the leave policy in the leave_type table; both are editable on the Setup tab or from the command line.
Each component's daily rate = base amount / payable days; leave deducts per the leave_type table,
which holds the (editable) leave policy.
All data lives in salary.db (SQLite) next to this file.
"""
import argparse
import calendar
import json
import math
import sqlite3
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

DB = Path(__file__).with_name("salary.db")
KINDS = ("basic", "wage", "allowance")

SCHEMA = """
CREATE TABLE IF NOT EXISTS component(
  name   TEXT PRIMARY KEY,
  amount REAL NOT NULL CHECK(amount >= 0),
  kind   TEXT NOT NULL CHECK(kind IN ('basic','wage','allowance')));
CREATE TABLE IF NOT EXISTS setting(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS holiday(day TEXT PRIMARY KEY, name TEXT);
CREATE TABLE IF NOT EXISTS deduction(  -- fixed monthly deductions, e.g. loans
  name   TEXT PRIMARY KEY,
  amount REAL NOT NULL CHECK(amount >= 0));
-- cut_* = fraction of that component kind's daily rate deducted per leave day
CREATE TABLE IF NOT EXISTS leave_type(
  name TEXT PRIMARY KEY,
  cut_basic REAL NOT NULL, cut_wage REAL NOT NULL, cut_allowance REAL NOT NULL,
  yearly_cap REAL);  -- days past the cap in a calendar year are deducted as 'unpaid'
CREATE TABLE IF NOT EXISTS leave(
  day  TEXT PRIMARY KEY,
  type TEXT NOT NULL REFERENCES leave_type(name),
  days REAL NOT NULL DEFAULT 1 CHECK(days IN (0.5, 1)));
CREATE TABLE IF NOT EXISTS monthly(
  month TEXT PRIMARY KEY,  -- YYYY-MM
  ot_normal  REAL NOT NULL DEFAULT 0,
  ot_holiday REAL NOT NULL DEFAULT 0,
  late_hours REAL NOT NULL DEFAULT 0);
"""

def _kinds(v):
    ks = [k.strip() for k in (v if isinstance(v, list) else str(v).split(",")) if str(k).strip()]
    if not ks or set(ks) - set(KINDS):
        raise ValueError(f"choose one or more of: {', '.join(KINDS)}")
    return ks


def _weekend(v):
    days = sorted({int(d) for d in (v if isinstance(v, list) else str(v).split(",")) if str(d).strip()})
    if any(not 0 <= d <= 6 for d in days) or len(days) == 7:
        raise ValueError("weekend must be some (not all) of 0=Mon ... 6=Sun")
    return days


def _weekday(v):
    d = int(v)
    if not 0 <= d <= 6:
        raise ValueError("must be a weekday number, 0=Mon ... 6=Sun")
    return d


def _number(lo, hi):
    def parse(v):
        x = float(v)
        if not lo <= x <= hi:
            raise ValueError(f"must be between {lo:g} and {hi:g}")
        return x
    return parse


def _end_day(v):
    d = int(v)
    if not 0 <= d <= 27:
        raise ValueError("pay period end day must be 1-27, or 0 for the calendar month")
    return d


SETTINGS = {  # key: (default, parser). Defaults follow Maldives conventions.
    "currency": ("MVR", lambda v: str(v).strip()[:8] or "MVR"),
    "weekend": ("4", _weekend),                    # weekday numbers, 0=Mon ... 6=Sun (4 = Friday)
    "week_start": ("6", _weekday),                 # first day of the week on the calendar (6 = Sunday)
    "hours_per_day": ("8", _number(0.5, 24)),
    "ot_normal": ("1.25", _number(0, 10)),         # overtime multiplier on working days
    "ot_holiday": ("1.5", _number(0, 10)),         # ... on weekend days and public holidays
    "hourly_basis": ("basic,wage", _kinds),        # component kinds in the hourly rate (overtime, lateness)
    "pension_rate": ("0.07", _number(0, 1)),
    "pension_basis": ("basic", _kinds),            # component kinds pension is taken from (after leave/lateness)
    "period_end_day": ("20", _end_day),            # pay period ends on this day; 0 = calendar month
}


def settings(db):
    stored = dict(db.execute("SELECT key, value FROM setting"))
    return {k: parse(stored.get(k, default)) for k, (default, parse) in SETTINGS.items()}


def set_settings(db, **values):
    for key, v in values.items():
        if key not in SETTINGS:
            raise ValueError(f"unknown setting {key!r}; one of: {', '.join(SETTINGS)}")
        parsed = SETTINGS[key][1](v)
        db.execute("INSERT OR REPLACE INTO setting VALUES (?,?)",
                   (key, ",".join(map(str, parsed)) if isinstance(parsed, list) else str(parsed)))


# Starting leave policy for a new database only; after that the leave_type table is the policy
# (edit it on the Setup tab or with set-leave-type).  name, cut_basic, cut_wage, cut_allowance, yearly_cap
DEFAULT_LEAVE_POLICY = [
    ("annual",    0, 0, 0, 30),
    ("sick",      0, 0, 0, 30),
    ("fol",       0, 0, 0, 10),   # family obligation / family responsibility
    ("maternity", 0, 0, 0, 60),
    ("paternity", 0, 0, 0, 3),
]
UNPAID = ("unpaid", 1, 1, 1, None)  # always present: days past a yearly limit are deducted as this


# Default public holidays (Maldives); check against the official list each year
FIXED_HOLIDAYS = [((1, 1), "New Year"), ((5, 1), "Labour Day"), ((7, 26), "Independence Day"),
                  ((11, 3), "Victory Day"), ((11, 11), "Republic Day")]
HIJRI_HOLIDAYS = [((1, 1), "Hijri New Year"), ((3, 1), "National Day"), ((3, 12), "Prophet's Birthday"),
                  ((4, 2), "Maldives Embraced Islam"), ((9, 1), "First day of Ramadan"),
                  ((10, 1), "Eid al-Fitr"), ((10, 2), "Eid al-Fitr holiday"), ((12, 9), "Hajj Day"),
                  ((12, 10), "Eid al-Adha"), ((12, 11), "Eid al-Adha holiday")]


def hijri_to_date(y, m, d):
    # ponytail: tabular Islamic calendar, can be 1-2 days off the moon-sighted date; fix with add/rm-holiday
    return date.fromordinal(d + math.ceil(29.5 * (m - 1)) + (y - 1) * 354 + (3 + 11 * y) // 30 + 227014)


def public_holidays(year):
    out = [(date(year, m, d), name) for (m, d), name in FIXED_HOLIDAYS]
    for hy in range(year - 580, year - 576):  # Hijri years overlapping this Gregorian year
        out += [(g, name) for (m, d), name in HIJRI_HOLIDAYS if (g := hijri_to_date(hy, m, d)).year == year]
    return sorted(out)


def connect(path=DB):
    db = sqlite3.connect(path)
    db.execute("PRAGMA foreign_keys = ON")
    db.executescript(SCHEMA)
    seed_leave_types(db)
    db.commit()
    return db


def seed_leave_types(db):
    """Default policy on an empty table only, so edits and removals stick."""
    if not db.execute("SELECT 1 FROM leave_type").fetchone():
        db.executemany("INSERT INTO leave_type VALUES (?,?,?,?,?)", DEFAULT_LEAVE_POLICY)
    db.execute("INSERT OR IGNORE INTO leave_type VALUES (?,?,?,?,?)", UNPAID)


def holidays(db):
    return {r[0] for r in db.execute("SELECT day FROM holiday")}


def is_off(d, hols, weekend):
    return d.weekday() in weekend or d.isoformat() in hols


def date_range(start, end=None):
    d, last = date.fromisoformat(start), date.fromisoformat(end or start)
    while d <= last:
        yield d
        d += timedelta(days=1)


def pay_period(year, month, end_day):
    """end_day 20: 21st of the previous month to the 20th. end_day 0: the calendar month."""
    if not end_day:
        return date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])
    return (date(year, month, 1) - timedelta(days=1)).replace(day=end_day + 1), date(year, month, end_day)


def calc(db, year, month):
    ym = f"{year:04d}-{month:02d}"
    cfg = settings(db)
    start, end = pay_period(year, month, cfg["period_end_day"])
    hols = holidays(db)
    days = list(date_range(start.isoformat(), end.isoformat()))
    weekend_days = sum(d.weekday() in cfg["weekend"] for d in days)
    off = {d.isoformat() for d in days if is_off(d, hols, cfg["weekend"])}
    payable = len(days) - len(off)
    if not payable:
        raise ValueError("this pay period has no payable days")

    comps = db.execute("SELECT name, amount, kind FROM component ORDER BY rowid").fetchall()
    pol = {r[0]: dict(zip(KINDS, r[1:4]), cap=r[4]) for r in db.execute("SELECT * FROM leave_type")}

    eff, dates = {}, []  # effective leave type -> days
    for day, typ, d in db.execute("SELECT day, type, days FROM leave WHERE day BETWEEN ? AND ? ORDER BY day",
                                  (start.isoformat(), end.isoformat())):
        dates.append((day, typ, d))
        if day in off:  # leave on a weekend day/holiday has no salary effect
            continue
        cap = pol[typ]["cap"]
        # yearly caps run per calendar year of the leave date (a period can span Dec/Jan)
        prior = db.execute("SELECT COALESCE(SUM(days), 0) FROM leave WHERE type = ? AND day >= ? AND day < ?",
                           (typ, day[:4] + "-01-01", day)).fetchone()[0]
        over = 0 if cap is None else min(d, max(0, prior + d - cap))
        eff[typ] = eff.get(typ, 0) + d - over
        if over:
            eff["unpaid"] = eff.get("unpaid", 0) + over

    def cut(amount, kind, typ, n):
        return amount / payable * n * pol[typ][kind]

    rows = [(name, amount, round(amount - sum(cut(amount, kind, t, n) for t, n in eff.items()), 2))
            for name, amount, kind in comps]
    leave = [(t, n, round(sum(cut(a, k, t, n) for _, a, k in comps), 2)) for t, n in eff.items() if n]

    normal, holiday, late_h = db.execute("SELECT ot_normal, ot_holiday, late_hours FROM monthly WHERE month = ?",
                                         (ym,)).fetchone() or (0, 0, 0)
    hourly = sum(a for _, a, k in comps if k in cfg["hourly_basis"]) / payable / cfg["hours_per_day"]
    ot_hours = normal * cfg["ot_normal"] + holiday * cfg["ot_holiday"]
    ot = round(hourly * ot_hours, 2)
    late = round(hourly * late_h, 2)  # deducted from basic salary

    pension_base = round(sum(r[2] for r, c in zip(rows, comps) if c[2] in cfg["pension_basis"])
                         - (late if "basic" in cfg["pension_basis"] else 0), 2)
    pension = round(pension_base * cfg["pension_rate"], 2)
    gross = round(sum(r[2] for r in rows) - late + ot, 2)
    deductions = db.execute("SELECT name, amount FROM deduction ORDER BY rowid").fetchall()
    used = dict(db.execute("SELECT type, SUM(days) FROM leave WHERE day BETWEEN ? AND ? GROUP BY type",
                           (f"{end.year}-01-01", end.isoformat())))  # year to date, for balances
    years = sorted({start.year, end.year})

    return dict(month=ym, start=start.isoformat(), end=end.isoformat(), days=len(days), weekend_days=weekend_days,
                holidays=len(off) - weekend_days, payable=payable, settings=cfg,
                period_holidays=db.execute("SELECT day, name FROM holiday WHERE day BETWEEN ? AND ? ORDER BY day",
                                           (start.isoformat(), end.isoformat())).fetchall(),
                rows=rows, leave=leave, leave_dates=dates, used=used, ot_normal=normal, ot_holiday=holiday,
                ot_hours=ot_hours, hourly=hourly, ot=ot,
                late_hours=late_h, late=late, pension_base=pension_base, pension=pension,
                deductions=deductions, gross=gross,
                no_holidays=[y for y in years if not any(h.startswith(f"{y}-") for h in hols)],
                net=round(gross - pension - sum(a for _, a in deductions), 2))


# --- actions: shared by the CLI and the web API ------------------------------------------------

def parse_month(month):
    d = date.fromisoformat(f"{month}-01")
    return d.year, d.month


def _name(name):
    if not str(name).strip():
        raise ValueError("name is required")
    return str(name).strip()


def set_component(db, name, amount, kind="allowance"):
    db.execute("INSERT INTO component VALUES (?,?,?) ON CONFLICT(name) DO UPDATE SET amount=excluded.amount,"
               " kind=excluded.kind", (_name(name), float(amount), kind))


def rm_component(db, name):
    db.execute("DELETE FROM component WHERE name = ?", (name,))


def set_deduction(db, name, amount):
    db.execute("INSERT INTO deduction VALUES (?,?) ON CONFLICT(name) DO UPDATE SET amount=excluded.amount",
               (_name(name), float(amount)))


def rm_deduction(db, name):
    db.execute("DELETE FROM deduction WHERE name = ?", (name,))


def add_holiday(db, day, name=None):
    db.execute("INSERT OR REPLACE INTO holiday VALUES (?,?)", (date.fromisoformat(day).isoformat(), name or None))


def rm_holiday(db, day):
    db.execute("DELETE FROM holiday WHERE day = ?", (day,))


def seed_holidays(db, year):
    hs = [(d.isoformat(), name) for d, name in public_holidays(int(year))]
    db.executemany("INSERT OR IGNORE INTO holiday VALUES (?,?)", hs)
    return hs


def add_leave(db, leave_type, start, end=None, half=False):
    """Mark start..end as leave; weekend days/holidays are skipped and returned."""
    if not db.execute("SELECT 1 FROM leave_type WHERE name = ?", (leave_type,)).fetchone():
        raise ValueError(f"unknown leave type {leave_type!r}")
    hols, weekend, skipped = holidays(db), settings(db)["weekend"], []
    for d in date_range(start, end):
        if is_off(d, hols, weekend):
            skipped.append(d.isoformat())
            continue
        db.execute("INSERT OR REPLACE INTO leave VALUES (?,?,?)", (d.isoformat(), leave_type, 0.5 if half else 1))
    return skipped


def _fraction(value, what):
    v = float(value)
    if not 0 <= v <= 1:
        raise ValueError(f"{what} deduction must be between 0 and 100%")
    return v


def set_leave_type(db, name, cut_basic=0, cut_wage=0, cut_allowance=0, yearly_cap=None):
    """Add or update a leave type. cut_* are fractions (0.5 = 50% of that daily rate deducted)."""
    cap = None if yearly_cap in (None, "") else float(yearly_cap)
    if cap is not None and cap < 0:
        raise ValueError("yearly limit can't be negative")
    db.execute("INSERT INTO leave_type VALUES (?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET cut_basic=excluded.cut_basic,"
               " cut_wage=excluded.cut_wage, cut_allowance=excluded.cut_allowance, yearly_cap=excluded.yearly_cap",
               (_name(name), _fraction(cut_basic, "basic"), _fraction(cut_wage, "wage"),
                _fraction(cut_allowance, "allowance"), cap))


def rm_leave_type(db, name):
    if name == UNPAID[0]:
        raise ValueError("'unpaid' is used for days past a yearly limit, so it can't be removed")
    if n := db.execute("SELECT COUNT(*) FROM leave WHERE type = ?", (name,)).fetchone()[0]:
        raise ValueError(f"{name!r} is marked on {n:g} day(s); clear those days first")
    db.execute("DELETE FROM leave_type WHERE name = ?", (name,))


def rm_leave(db, start, end=None):
    db.execute("DELETE FROM leave WHERE day BETWEEN ? AND ?", (start, end or start))


def set_monthly(db, month, **values):
    """Set any of ot_normal, ot_holiday, late_hours for a month, keeping the others."""
    parse_month(month)
    cols = ("ot_normal", "ot_holiday", "late_hours")
    if unknown := set(values) - set(cols):
        raise ValueError(f"unknown field(s): {', '.join(unknown)}")
    db.execute("INSERT OR IGNORE INTO monthly(month) VALUES (?)", (month,))
    for col, v in values.items():  # col is whitelisted above
        db.execute(f"UPDATE monthly SET {col} = ? WHERE month = ?", (float(v or 0), month))


def state(db, month):
    """Everything the web page needs for one month."""
    y, m = parse_month(month)
    c = calc(db, y, m)
    return dict(
        month=f"{y:04d}-{m:02d}", calc=c, settings=c["settings"],
        components=[dict(name=n, amount=a, kind=k) for n, a, k in db.execute("SELECT * FROM component ORDER BY rowid")],
        deductions=[dict(name=n, amount=a) for n, a in db.execute("SELECT * FROM deduction ORDER BY rowid")],
        leave_types=[dict(name=r[0], cut_basic=r[1], cut_wage=r[2], cut_allowance=r[3], cap=r[4])
                     for r in db.execute("SELECT * FROM leave_type")],
        holidays=[dict(day=d, name=n) for d, n in
                  db.execute("SELECT * FROM holiday WHERE day LIKE ? ORDER BY day", (f"{y:04d}-%",))])


ACTIONS = {f.__name__: f for f in (set_component, rm_component, set_deduction, rm_deduction, add_holiday,
                                   rm_holiday, seed_holidays, add_leave, rm_leave, set_monthly,
                                   set_leave_type, rm_leave_type, set_settings)}


# --- web UI ----------------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    def reply(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def run(self, fn):
        db = connect()
        try:
            with db:
                self.reply(200, {"result": fn(db)})
        except (ValueError, TypeError, sqlite3.Error) as e:
            self.reply(400, {"error": str(e)})
        finally:
            db.close()

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/":
            return self.reply(200, Path(__file__).with_name("index.html").read_bytes(), "text/html; charset=utf-8")
        if url.path == "/api/state":
            month = parse_qs(url.query).get("month", [date.today().strftime("%Y-%m")])[0]
            return self.run(lambda db: state(db, month))
        self.reply(404, {"error": "not found"})

    def do_POST(self):
        fn = ACTIONS.get(urlparse(self.path).path.removeprefix("/api/"))
        # JSON-only: a cross-site form can't send this content type without a CORS preflight we never answer
        if not fn or self.headers.get("Content-Type") != "application/json":
            return self.reply(404, {"error": "not found"})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        except json.JSONDecodeError as e:
            return self.reply(400, {"error": str(e)})
        if not isinstance(body, dict):
            return self.reply(400, {"error": "expected a JSON object"})
        self.run(lambda db: fn(db, **body))


def serve(port):
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"Salary Calculator: http://127.0.0.1:{port}  (Ctrl+C to stop)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


# --- CLI -------------------------------------------------------------------------------------

def print_calc(r):
    m = lambda v: f"{v:>12,.2f}"
    cfg = r["settings"]
    print(f"{r['month']} ({r['start']} to {r['end']}): {r['days']} days - {r['weekend_days']} weekend days"
          f" - {r['holidays']} holidays"
          f" = {r['payable']} payable days\n")
    print(f"{'Component':<24}{'Base':>12}{'Paid':>12}")
    for name, base, paid in r["rows"]:
        print(f"{name:<24}{m(base)}{m(paid)}")
    if r["leave"]:
        print(f"\n{'Leave':<24}{'Days':>12}{'Deducted':>12}")
        for t, n, amt in r["leave"]:
            print(f"{t:<24}{m(n)}{m(amt)}")
        print("  dates: " + ", ".join(f"{d} {t}{' (half)' if n == 0.5 else ''}" for d, t, n in r["leave_dates"]))
    print(f"\nLate: {r['late_hours']:g}h @ {r['hourly']:,.2f}/h (from basic){m(-r['late'])}")
    print(f"Overtime: {r['ot_normal']:g}h x{cfg['ot_normal']:g} + {r['ot_holiday']:g}h x{cfg['ot_holiday']:g}"
          f" @ {r['hourly']:,.2f}/h{m(r['ot'])}")
    print(f"{'Gross':<36}{m(r['gross'])}")
    label = f"Pension {cfg['pension_rate']:.0%} of {r['pension_base']:,.2f}"
    print(f"{label:<36}{m(-r['pension'])}")
    for name, amount in r["deductions"]:
        print(f"{name:<36}{m(-amount)}")
    print(f"{'Net estimate (' + cfg['currency'] + ')':<36}{m(r['net'])}")
    for y in r["no_holidays"]:
        print(f"\nWARNING: no holidays set for {y}; run: seed-holidays {y}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("serve", help="start the web UI").add_argument("--port", type=int, default=8000)

    s = sub.add_parser("set-component", help="set a base amount, e.g. set-component 'Basic Salary' 8000 --kind basic")
    s.add_argument("name"); s.add_argument("amount", type=float)
    s.add_argument("--kind", choices=KINDS, default="allowance", help="default: allowance")
    sub.add_parser("rm-component").add_argument("name")
    sub.add_parser("components", help="list base amounts and deductions")

    s = sub.add_parser("add-holiday", help="add-holiday 2026-11-03 'Victory Day'")
    s.add_argument("day"); s.add_argument("name", nargs="?")
    sub.add_parser("rm-holiday").add_argument("day")
    sub.add_parser("holidays", help="list holidays for a year").add_argument("year")
    sub.add_parser("seed-holidays", help="add default public holidays for a year (check Hijri dates)"
                   ).add_argument("year", type=int)

    s = sub.add_parser("set-deduction", help="fixed monthly deduction, e.g. set-deduction 'Bank Loan' 1500")
    s.add_argument("name"); s.add_argument("amount", type=float)
    sub.add_parser("rm-deduction").add_argument("name")

    s = sub.add_parser("add-leave", help="add-leave sick 2026-11-10 [2026-11-12] [--half]; skips Fridays/holidays")
    s.add_argument("type"); s.add_argument("start"); s.add_argument("end", nargs="?")
    s.add_argument("--half", action="store_true", help="half day (single date)")
    s = sub.add_parser("rm-leave"); s.add_argument("start"); s.add_argument("end", nargs="?")
    sub.add_parser("leave-types", help="show leave policy table")
    s = sub.add_parser("set-leave-type", help="add/update a leave type, e.g. set-leave-type annual --allowance 50 --cap 30")
    s.add_argument("name")
    for k in ("basic", "wage", "allowance"):
        s.add_argument(f"--{k}", type=float, default=0, metavar="PCT", help=f"%% of daily {k} rate deducted (default 0)")
    s.add_argument("--cap", type=float, help="days per calendar year (default: no limit)")
    sub.add_parser("rm-leave-type").add_argument("name")

    s = sub.add_parser("set-ot", help="set-ot 2026-11 10 [4]: normal hours, Friday/holiday hours")
    s.add_argument("month"); s.add_argument("normal", type=float); s.add_argument("holiday", type=float, nargs="?", default=0)
    s = sub.add_parser("set-late", help="set-late 2026-11 0.18: late hours in the month (minutes / 60)")
    s.add_argument("month"); s.add_argument("hours", type=float)

    sub.add_parser("settings", help="show pay rules")
    s = sub.add_parser("set-setting", help="change a pay rule, e.g. set-setting weekend 5,6 (see: settings)")
    s.add_argument("key", choices=list(SETTINGS)); s.add_argument("value")

    sub.add_parser("calc", help="calc 2026-11").add_argument("month")

    a = p.parse_args()
    if a.cmd == "serve":
        return serve(a.port)
    db = connect()
    try:
        with db:
            if a.cmd == "set-component":
                set_component(db, a.name, a.amount, a.kind)
            elif a.cmd == "rm-component":
                rm_component(db, a.name)
            elif a.cmd == "components":
                for name, amount, kind in db.execute("SELECT * FROM component ORDER BY rowid"):
                    print(f"{name:<24}{amount:>12,.2f}  {kind}")
                for name, amount in db.execute("SELECT * FROM deduction ORDER BY rowid"):
                    print(f"{name:<24}{-amount:>12,.2f}  deduction")
            elif a.cmd == "set-deduction":
                set_deduction(db, a.name, a.amount)
            elif a.cmd == "rm-deduction":
                rm_deduction(db, a.name)
            elif a.cmd == "seed-holidays":
                for day, name in seed_holidays(db, a.year):
                    print(day, date.fromisoformat(day).strftime("%a"), name)
                print("Hijri dates are estimates; adjust with rm-holiday/add-holiday after moon sighting.")
            elif a.cmd == "add-holiday":
                add_holiday(db, a.day, a.name)
            elif a.cmd == "rm-holiday":
                rm_holiday(db, a.day)
            elif a.cmd == "holidays":
                for day, name in db.execute("SELECT * FROM holiday WHERE day LIKE ? ORDER BY day", (f"{a.year}-%",)):
                    print(day, name or "")
            elif a.cmd == "add-leave":
                for d in add_leave(db, a.type, a.start, a.end, a.half):
                    print(f"skip {d} (Friday/holiday)")
            elif a.cmd == "rm-leave":
                rm_leave(db, a.start, a.end)
            elif a.cmd == "leave-types":
                print(f"{'type':<14}{'cut basic':>10}{'cut wage':>10}{'cut allow':>10}{'cap/yr':>8}")
                for n, b, w, al, cap in db.execute("SELECT * FROM leave_type"):
                    print(f"{n:<14}{b:>10.0%}{w:>10.0%}{al:>10.0%}{'' if cap is None else f'{cap:g}':>8}")
            elif a.cmd == "set-leave-type":
                set_leave_type(db, a.name, a.basic / 100, a.wage / 100, a.allowance / 100, a.cap)
            elif a.cmd == "rm-leave-type":
                rm_leave_type(db, a.name)
            elif a.cmd == "set-ot":
                set_monthly(db, a.month, ot_normal=a.normal, ot_holiday=a.holiday)
            elif a.cmd == "set-late":
                set_monthly(db, a.month, late_hours=a.hours)
            elif a.cmd == "settings":
                for k, v in settings(db).items():
                    print(f"{k:<16}{','.join(map(str, v)) if isinstance(v, list) else f'{v:g}' if isinstance(v, float) else v}")
            elif a.cmd == "set-setting":
                set_settings(db, **{a.key: a.value})
            elif a.cmd == "calc":
                print_calc(calc(db, *parse_month(a.month)))
    except (ValueError, sqlite3.Error) as e:
        p.error(str(e))


if __name__ == "__main__":
    main()
