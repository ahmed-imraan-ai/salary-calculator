# Salary Calculator

Estimates monthly pay from your base amounts, leave, overtime, lateness, pension and loans, and shows a
payslip-style breakdown. Everything is configurable: pay period, weekend days, week start, working hours, overtime rates,
pension, currency, leave policy and holidays. The defaults follow Maldives conventions (Friday weekend,
1.25×/1.5× overtime, 7% pension, MVR, Maldives public holidays).

Needs only Python 3.9+, with no packages to install. Data is stored in `salary.db` (SQLite) next to the script.

## Quick start

```sh
./start.sh          # http://127.0.0.1:8000
./start.sh 9000     # another port
```

On first run this creates `salary.db` with the current year's public holidays. Then open the page and:

1. **Setup** tab: check the pay rules and leave policy, then add your base amounts (basic salary, daily wage,
   allowances) and any monthly deductions such as loans.
2. **Pay period** tab: pick a leave type and click days on the calendar, then enter overtime hours and minutes late.
3. Read the estimate on the payslip panel.

The server only listens on `127.0.0.1`, so it can't be reached from other machines.

### Your employer's rules

Put the commands for your employer's rules in `local/setup.sh` (the `local/` folder is git-ignored). `start.sh`
runs it once, when it creates a new database, so later changes on the Setup tab aren't overwritten. Example:

```sh
#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
python3 salary.py set-setting period_end_day 20
python3 salary.py set-leave-type annual --allowance 50 --cap 30
python3 salary.py set-leave-type sick --wage 100 --allowance 100 --cap 30
```

## How pay is calculated

| Item | Rule (defaults in brackets) |
|---|---|
| Pay period | Ends on a set day each month [21st to 20th], or the calendar month |
| Payable days | Days in the period − weekend days [Friday] − public holidays |
| Daily rate | Each base amount ÷ payable days |
| Hourly rate | Chosen amounts [basic + daily wage] ÷ payable days ÷ hours per day [8] |
| Overtime | Hourly rate × (working-day hours × [1.25] + weekend/holiday hours × [1.5]) |
| Lateness | Hourly rate × hours late, taken from basic salary |
| Pension | Rate [7%] of chosen amounts as paid [basic salary, after leave and lateness] |
| Deductions | Fixed monthly amounts (loans and similar), after pension |

### Pay rules

Set on the Setup tab, or with `python3 salary.py set-setting KEY VALUE` (`python3 salary.py settings` lists them):

| Key | Meaning | Default |
|---|---|---|
| `currency` | Label shown with amounts | `MVR` |
| `period_end_day` | Pay period ends on this day (1–27); `0` = calendar month | `20` |
| `weekend` | Weekend days, `0`=Mon … `6`=Sun, comma-separated | `4` (Friday) |
| `week_start` | First day of the week on the calendar, `0`=Mon … `6`=Sun | `6` (Sunday) |
| `hours_per_day` | Working hours per day | `8` |
| `ot_normal` | Overtime multiplier on working days | `1.25` |
| `ot_holiday` | Overtime multiplier on weekend days and holidays | `1.5` |
| `hourly_basis` | Amount kinds in the hourly rate: `basic`, `wage`, `allowance` | `basic,wage` |
| `pension_rate` | Pension contribution (0.07 = 7%) | `0.07` |
| `pension_basis` | Amount kinds pension is taken from | `basic` |

### Leave policy

Each leave type sets what share of each daily rate is deducted per leave day (for basic salary, daily wage and
allowances separately), plus an optional limit of days per calendar year. 0% means fully paid. Edit the rules on
the Setup tab or with `set-leave-type`, for example:

```sh
python3 salary.py set-leave-type annual --allowance 50 --cap 30   # keeps basic + wage, half of allowances
python3 salary.py set-leave-type sick --wage 100 --allowance 100 --cap 30   # basic salary only
python3 salary.py set-leave-type official                          # fully paid, no limit
```

- A new database starts with annual (30 days), sick (30), family obligation (10), maternity (60) and paternity (3),
  all fully paid, plus `unpaid`. After that the database is the policy: edits and removals are kept.
- `unpaid` deducts everything and can't be removed. Days past a yearly limit are deducted as unpaid.
- Limits count by calendar year, even when a pay period spans December and January.
- Leave can't be put on weekend days or holidays, because they aren't payable days. Half days are supported.

### Holidays

"Add public holidays" (or `seed-holidays YEAR`) fills in the Maldives public holidays: 5 fixed dates and 10 Hijri
dates. The Hijri dates come from the arithmetic Islamic calendar and can be a day or two off the moon-sighted date.
Check them each year and correct them, or add your own, on the Setup tab.

## Command line

Everything on the page can also be done from the terminal:

```sh
python3 salary.py set-component "Basic Salary" 8000 --kind basic
python3 salary.py set-component "Daily Wage" 2500 --kind wage
python3 salary.py set-component "Special" 4000              # allowance by default
python3 salary.py set-deduction "Bank Loan" 1500
python3 salary.py seed-holidays 2026
python3 salary.py add-leave sick 2026-11-09 2026-11-10       # date range; skips weekend days/holidays
python3 salary.py add-leave annual 2026-11-12 --half
python3 salary.py set-ot 2026-11 10 4                        # working-day hours, weekend/holiday hours
python3 salary.py set-late 2026-11 0.25                      # hours (minutes / 60)
python3 salary.py calc 2026-11
```

Run `python3 salary.py -h` for all commands.

## Files

| File | Purpose |
|---|---|
| `salary.py` | Calculation, SQLite storage, command line and web server |
| `index.html` | Web page |
| `start.sh` | Checks Python, creates the database on first run, starts the server |
| `test_salary.py` | Worked examples with made-up figures: `python3 test_salary.py` |
| `salary.db` | Your data, created on first run (git-ignored) |
| `local/setup.sh` | Optional: your employer's rules, run on first start (git-ignored) |

## Known limits

- Payroll systems may round lateness down where this rounds normally, so expect occasional 0.01 differences.
- Yearly limits count only the days marked, and leave isn't marked on weekend days or holidays.
- Entitlement rules such as "after 12 months of service" aren't checked.
