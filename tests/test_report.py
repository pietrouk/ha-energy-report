#!/usr/bin/env python3
"""Exercise the arithmetic and the message, with no Home Assistant involved.

usage: python3 tests/test_report.py
"""
import contextlib
import html
import importlib
import io
import random
import re
import sys
import types
from datetime import datetime
from zoneinfo import ZoneInfo
from datetime import timezone as _tz
from pathlib import Path

# report, message and window import nothing from Home Assistant on purpose, but
# the package's own __init__ does. Standing in a bare module with the right
# __path__ lets their relative imports resolve without running it, so the maths
# can be tested with nothing installed.
PACKAGE = Path(__file__).resolve().parent.parent / "custom_components" / "energy_report"
stub = types.ModuleType("energy_report")
stub.__path__ = [str(PACKAGE)]
sys.modules["energy_report"] = stub

_message = importlib.import_module("energy_report.message")
render, peak_text, charge_text = _message.render, _message.peak_text, _message.charge_text
render_tables = _message.render_tables
_report = importlib.import_module("energy_report.report")
Bucket, summarise, split, choose_fallback = _report.Bucket, _report.summarise, _report.split, _report.choose_fallback
first_peak, first_low = _report.first_peak, _report.first_low
Totals = _report.Totals
scheduled_price = _report.scheduled_price
_window = importlib.import_module("energy_report.window")
span_label, window_for, days_between = _window.span_label, _window.window_for, _window.days_between
is_rolling = _window.is_rolling
previous_window = _window.previous_window
Comparison, comparison = _message.Comparison, _message.comparison

failures = 0


def check(label, got, want):
    global failures
    ok = got == want
    failures += not ok
    print(f"  {'ok  ' if ok else 'FAIL'} {label}: {got!r}" + ("" if ok else f" (expected {want!r})"))


def plain(message):
    return html.unescape(re.sub(r"</?(?:b|i|pre)>", "", re.sub(r"(?<!\n)<pre>", "\n", message)))


def line_with(text, start):
    """The message's line beginning with `start`, or None."""
    return next((line for line in text.splitlines() if line.startswith(start)), None)


def section(text, heading):
    """One paragraph of the message, from its heading to the next blank line."""
    return text.split(heading, 1)[1].split("\n\n", 1)[0] if heading in text else ""


def invariants(label, message):
    """The earnings block adds up, and every £ in the body traces to it:
    "worth" is the house-load term, the battery's "imported for" the imported
    term, and the solar and battery "exported for" amounts sum to the export
    term. The house's own "imported for" is informational and a planner's
    figure is "included in the total"; neither is a term. The Grid import is
    the house's and the battery's imports together, and the Bill is that,
    less the export term, plus any standing charge."""
    text = plain(message)
    money = r"(-?)£(\d+\.\d\d)"
    price = r"(?: at -?\d+\.\dp)?"

    def find(pattern, where, default=0.0):
        m = re.search(pattern, where, re.M)
        if not m:
            return default
        sign, amount = m.groups()[-2:]
        return round((-1 if sign else 1) * float(amount), 2)

    def contribution(label_, where):
        """A signed earnings term: '+£0.56 exported' is +0.56."""
        m = re.search(r"^([+-])£(\d+\.\d\d) " + label_ + "$", where, re.M)
        return round((1 if m.group(1) == "+" else -1) * float(m.group(2)), 2) if m else 0.0

    earnings = section(text, "💷 Total earnings")
    home = find(r"^" + money + " house load saved by", earnings)
    exported = contribution("exported", earnings)
    imported = -contribution("imported into the battery", earnings)
    total = find(r"^= " + money + "$", earnings, None)
    check(f"{label}: earnings add up", round(home + exported - imported, 2), total)

    house = section(text, "🏠 House")
    battery = section(text, "🔋 Battery")
    solar = section(text, "☀️ Solar")
    check(f"{label}: 'worth' is the house-load term", find(r"kWh worth " + money, house), home)
    grid = section(text, "⚡ Grid")
    check(f"{label}: the Grid export is the export term",
          find(r"kWh exported" + price + " for " + money, grid), exported)
    solar_sold = find(r"exported" + price + " for " + money, solar)
    battery_sold = find(r"exported" + price + " for " + money, battery)
    check(f"{label}: solar and battery export amounts make the export term",
          round(solar_sold + battery_sold, 2), exported)
    check(f"{label}: battery 'imported for' is the imported term",
          find(r"imported" + price + " for " + money, battery), imported)
    house_imported = find(r"imported" + price + " for " + money, house)
    bought = find(r"kWh imported" + price + " for " + money, grid)
    check(f"{label}: the Grid import is the house's plus the battery's",
          round(house_imported + imported, 2), bought)

    bill = section(text, "🧾 Bill")
    total_bill = find(r"^Bill total " + money + ":", bill, None)
    bill_imported = find(money + " imported", bill, None)
    bill_exported = find(money + " exported", bill, None)
    standing = find(money + " standing charge", bill)
    check(f"{label}: the Bill's import is the Grid import", bill_imported, bought)
    check(f"{label}: the Bill's export is the export term, taken off", bill_exported, round(-exported, 2))
    check(f"{label}: the Bill adds up", round(bill_imported + bill_exported + standing, 2), total_bill)

    body = "\n".join(l for l in text.split("☀️")[1].splitlines()
                     if "included in the total" not in l and not l.startswith("<i>"))
    # Octopoints are worth money but are not in the bill.
    points_worth = find(r"points, worth " + money, section(text, "🐙 Octopoints"))
    allowed = {f"{abs(v):.2f}" for v in (home, exported, imported, solar_sold, battery_sold, house_imported,
                                         bought, standing, total_bill, points_worth)}
    check(f"{label}: no other money in the body",
          [a for a in re.findall(r"£(\d+\.\d\d)", body) if a not in allowed], [])

    # Each price is the flow's true average: the kWh at that price gives the
    # money, to within what rounding the kWh (0.05), the price (0.05p) and the
    # pennies (0.005) can move it. The Export total is the sum of two rounded
    # flows, so its kWh and pennies can each be out by twice as much.
    off = []
    for kwh, total, pence, sign, pounds in re.findall(
            r"(\d+\.\d) (kWh )?(?:im|ex)ported at (-?\d+\.\d)p for (-?)£(\d+\.\d\d)", body):
        kwh, rate, parts = float(kwh), float(pence) / 100, 2 if total else 1
        amount = (-1 if sign else 1) * float(pounds)
        if abs(kwh * rate - amount) > parts * (0.05 * abs(rate) + 0.005) + kwh * 0.0005 + 0.0001:
            off.append((kwh, pence, amount))
    check(f"{label}: every price matches its kWh and money", off, [])


def adds_up(label, message):
    """Parse the kWh out of each paragraph: every total is the sum of the parts
    beside it, and each flow reads the same in every paragraph it appears in."""
    t = plain(message)
    num = r"(-?\d+(?:\.\d+)?)"

    def grab(pattern, default=None, where=None):
        m = re.search(pattern, t if where is None else where)
        return tuple(float(g) for g in m.groups()) if m else default

    gen, = grab(r"Generated " + num + " kWh")
    solar = grab(num + " to the house, " + num + " into the battery, " + num + " exported")
    s2h, s2b, s2g = solar if solar else (*grab(num + " to the house, " + num + " exported"),)[:1] + (0.0,) + \
        grab(num + " to the house, " + num + " exported")[1:]
    check(f"{label}: solar parts add up", round(s2h + s2b + s2g, 1), gen)

    c_tot = c_grid = d_tot = b2h = b2g = 0.0
    if "🔋" in t:
        charged = grab(r"Charged " + num + " kWh: " + num + " from solar, " + num + " imported")
        if charged:
            c_tot, c_sol, c_grid = charged
            check(f"{label}: charged parts add up", round(c_sol + c_grid, 1), c_tot)
            check(f"{label}: battery 'from solar' is solar 'into the battery'", c_sol, s2b)
        else:
            only = grab(r"Charged " + num + " kWh, all from solar")
            c_tot = only[0] if only else 0.0
            check(f"{label}: an all-solar charge is solar 'into the battery'", c_tot, s2b)
        supplied = grab(r"Supplied " + num + " kWh: " + num + " to the house, " + num + " exported")
        if supplied:
            d_tot, b2h, b2g = supplied
            check(f"{label}: supplied parts add up", round(b2h + b2g, 1), d_tot)
        else:
            only = grab(r"Supplied " + num + " kWh, all to the house")
            d_tot = b2h = only[0] if only else 0.0
        level = re.search(r"Level [\d.]+% → [\d.]+%: (.*)", t)
        if level:
            # Stored, less what was drawn from earlier, plus what was lost, is
            # what went in and did not come out.
            parts = level.group(1)
            stored = grab(num + " kWh stored for later", (0.0,), where=parts)[0]
            drawn = grab(r"ran on " + num + " kWh", (0.0,), where=parts)[0]
            lost = grab(num + "(?: kWh)? lost in the battery", (0.0,), where=parts)[0]
            check(f"{label}: stored, drawn and lost make charged minus supplied",
                  round(stored - drawn + lost, 1), round(c_tot - d_tot, 1))
            check(f"{label}: nothing is lost below zero", lost >= 0, True)
        else:
            sign, net = re.search(r"Net ([+-]?)" + num + " kWh", t).groups()
            check(f"{label}: net is charged minus supplied",
                  round((1 if sign == "+" else -1) * float(net), 1), round(c_tot - d_tot, 1))

    house = section(t, "🏠 House")
    used, home = grab(r"Used " + num + r" kWh, \d+% from [a-z &]+, " + num + " kWh worth", where=house)
    h_sol, = grab(num + " straight from solar", where=house)
    h_bat = grab(r"straight from solar, " + num + " from the battery", (0.0,), where=house)[0]
    h_grid = grab(num + " imported", (0.0,), where=house)[0]
    check(f"{label}: house parts add up", round(h_sol + h_bat + h_grid, 1), used)
    check(f"{label}: 'worth' covers solar plus battery", round(h_sol + h_bat, 1), home)
    check(f"{label}: house 'from solar' is solar 'to the house'", h_sol, s2h)
    check(f"{label}: house 'from the battery' is the battery's 'to the house'", h_bat, b2h)

    exp_tot, = grab(num + " kWh exported")
    split_ = grab(r"kWh exported[^:\n]*: " + num + " from solar, " + num + " from the battery")
    e_sol, e_bat = split_ if split_ else (exp_tot, 0.0)
    check(f"{label}: export parts add up", round(e_sol + e_bat, 1), exp_tot)
    check(f"{label}: export 'from solar' is solar 'exported'", e_sol, s2g)
    check(f"{label}: export 'from the battery' is the battery's 'exported'", e_bat, b2g)

    imp_tot, = grab(num + " kWh imported")
    parts = grab(r"kWh imported[^:\n]*: " + num + " to the house, " + num + " into the battery")
    i_house, i_bat = parts if parts else (imp_tot, 0.0)
    check(f"{label}: import parts add up", round(i_house + i_bat, 1), imp_tot)
    check(f"{label}: import 'to the house' is the house's 'imported'", i_house, h_grid)
    check(f"{label}: import 'into the battery' is the battery's 'imported'", i_bat, c_grid)


RATE = 0.2635
EXPORT = 0.12

print("== every counter closes, in every bucket")
# Random buckets across the whole plausible range, including ones the counters
# could never produce. The house, solar, battery-out and export equations close
# whatever the input; battery-in and import close whenever the counters balance.
rng = random.Random(4)
bad = []
for _ in range(5000):
    p, i, e, c, d = (round(rng.uniform(0, 3), 2) * (rng.random() < 0.7) for _ in range(5))
    f = split(p, i, e, c, d)
    closes = {
        "house": abs(f["s2h"] + f["b2h"] + f["g2h"] - f["house"]) < 1e-9,
        "solar": abs(f["s2h"] + f["s2b"] + f["s2g"] - p) < 1e-9,
        "battery out": abs(f["b2h"] + f["b2g"] + f["b2b"] - d) < 1e-9,
        "export": abs(f["s2g"] + f["b2g"] + f["g2g"] - e) < 1e-9,
        "none negative": min(f.values()) >= 0,
    }
    if p + i + d - e - c >= 0:
        closes["battery in"] = abs(f["s2b"] + f["g2b"] + f["b2b"] - c) < 1e-9
        closes["import"] = abs(f["g2h"] + f["g2b"] + f["g2g"] - i) < 1e-9
    bad += [(k, (p, i, e, c, d)) for k, ok in closes.items() if not ok]
check("5000 random buckets: nothing fails to close", bad[:3], [])

print("\n== a normal day")
# Every bucket balances: solar + import + discharge == house + export + charge.
#   1  night      pv 0.0  imp 0.4  dis 1.1                    -> house 1.5
#   2  morning    pv 6.0  imp 0.6            chg 4.6          -> house 2.0, grid tops up the battery
#   3  afternoon  pv 6.4           dis 1.4          exp 3.2   -> house 4.6, 1.4 sold from the battery
DAY = [
    Bucket(pv=0.0, imported=0.4, discharged=1.1, import_rate=RATE, export_rate=EXPORT),
    Bucket(pv=6.0, imported=0.6, charged=4.6, import_rate=RATE, export_rate=EXPORT),
    Bucket(pv=6.4, discharged=1.4, exported=3.2, import_rate=RATE, export_rate=EXPORT),
]
t = summarise(DAY)
check("house is derived from the counters", round(t.house, 2), 8.1)
check("solar goes house, battery, grid",
      (round(t.solar_to_house, 2), round(t.solar_to_battery, 2), round(t.solar_to_grid, 2)), (6.6, 4.0, 1.8))
check("battery goes house, grid", (round(t.battery_to_house, 2), round(t.battery_to_grid, 2)), (1.1, 1.4))
check("grid goes house, battery", (round(t.grid_to_house, 2), round(t.grid_to_battery, 2)), (0.4, 0.6))
check("coverage counts solar and battery", round(t.covered), 95)
check("home used is solar plus battery at the rate used", round(t.home_value, 4), round(7.7 * RATE, 4))
check("exported is everything sold", round(t.export_value, 4), round(3.2 * EXPORT, 4))
check("grid charging is a cost against the total", round(t.battery_cost, 4), round(0.6 * RATE, 4))
check("total is home used + exported - grid charging", round(t.total_earnings, 3),
      round(7.7 * RATE + 3.2 * EXPORT - 0.6 * RATE, 3))
check("which is house value minus the net grid bill", round(t.total_earnings, 3),
      round(8.1 * RATE - ((0.4 + 0.6) * RATE - 3.2 * EXPORT), 3))

print("\n== nothing is counted twice")
check("solar only stored earns nothing yet",
      summarise([Bucket(pv=3.0, charged=3.0, import_rate=RATE)]).total_earnings, 0.0)
check("it is valued when the house uses it",
      round(summarise([Bucket(discharged=3.0, import_rate=RATE)]).home_value, 4), round(3 * RATE, 4))
spread = summarise([Bucket(imported=2.0, charged=2.0, import_rate=0.1529),
                    Bucket(discharged=2.0, import_rate=0.3566)])
check("charge cheap, use at peak: exactly the spread",
      round(spread.total_earnings, 4), round(2 * 0.3566 - 2 * 0.1529, 4))
trade = summarise([Bucket(imported=5.0, charged=5.0, import_rate=0.1529),
                   Bucket(discharged=4.5, exported=4.5, import_rate=0.3566, export_rate=0.30)])
check("charge cheap, sell dear: sale in exported", round(trade.export_value, 4), round(4.5 * 0.30, 4))
check("purchase in grid charging", round(trade.battery_cost, 4), round(5 * 0.1529, 4))
check("the gain, net of round-trip loss", round(trade.total_earnings, 4), round(4.5 * 0.30 - 5 * 0.1529, 4))
before = summarise([Bucket(imported=5.0, charged=5.0, import_rate=0.1529)])
after = summarise([Bucket(discharged=4.5, exported=4.5, export_rate=0.30)])
check("a trade split across two reports adds up to the whole",
      round(before.total_earnings + after.total_earnings, 4), round(trade.total_earnings, 4))
check("grid energy never earns on its own",
      summarise([Bucket(imported=2.0, import_rate=RATE)]).total_earnings, 0.0)

print("\n== noise inside a bucket is kept out of real flows")
churn = summarise([Bucket(charged=1.0, discharged=1.0, import_rate=RATE)])
check("charge and discharge in one bucket is churn", round(churn.battery_churn, 2), 1.0)
check("churn is not a grid charge", churn.battery_cost, 0.0)
check("churn is not an export", churn.export_value, 0.0)
hunt = summarise([Bucket(imported=0.02, exported=0.02, import_rate=RATE, export_rate=EXPORT)])
check("meter hunting is recorded as hunting", round(hunt.grid_hunting, 2), 0.02)
check("meter hunting is not a battery export", hunt.battery_to_grid, 0.0)
check("meter hunting earns nothing", hunt.export_value, 0.0)

print("\n== rates are per bucket")
priced = summarise([Bucket(pv=1.0, import_rate=0.2635), Bucket(pv=1.0, import_rate=0.3485),
                    Bucket(pv=1.0, import_rate=0.2635)])
check("each hour at its own rate", round(priced.home_value, 4), round(0.2635 + 0.3485 + 0.2635, 4))
check("beats one flat rate by exactly the session bonus", round(priced.home_value - 3 * 0.2635, 4), 0.085)
check("nothing estimated when every bucket is priced", priced.estimated, False)
mixed = summarise([Bucket(pv=1.0, import_rate=0.3485), Bucket(pv=1.0)], fallback_import_rate=0.2635)
check("an unpriced bucket uses the fallback", round(mixed.home_value, 4), round(0.3485 + 0.2635, 4))
check("partly estimated", (mixed.estimated, mixed.fully_estimated), (True, False))

print("\n== the fallback is never the live price if anything else exists")
# The bug behind a £3.08 report: unpriced buckets took the live rate at 19:00,
# which was peak plus a saving session.
check("the average attribute wins", round(choose_fallback(26.35, 30.0, [0.4503], 44.07, 100), 4), 0.2635)
check("then the configured fallback", round(choose_fallback(None, 25.47, [0.4503], 44.07, 100), 4), 0.2547)
check("a zero configured fallback is ignored", round(choose_fallback(None, 0, [0.2635, 0.3566], 44.07, 100), 4),
      round((0.2635 + 0.3566) / 2, 4))
check("then the mean of what was recorded", round(choose_fallback(None, None, [0.2635, None, 0.3566], 44.07, 100), 4),
      round((0.2635 + 0.3566) / 2, 4))
check("the live price only as a last resort", round(choose_fallback(None, None, [], 44.07, 100), 4), 0.4407)
check("nothing at all is zero, not an error", choose_fallback(None, None, [], "unavailable", 100), 0.0)
check("a NaN average is skipped", round(choose_fallback(float("nan"), 25.47, [], None, 100), 4), 0.2547)

print("\n== awkward input")
check("nothing at all", (summarise([]).house, summarise([]).covered), (0.0, 0.0))
check("a bucket that nets negative is not a negative house",
      summarise([Bucket(exported=0.01)]).house, 0.0)
check("a null change is zero", summarise([Bucket(pv=None, imported=2.0)]).pv, 0.0)
check("a NaN is treated as missing", summarise([Bucket(pv=float("nan"), imported=2.0)]).pv, 0.0)
odd = summarise([Bucket(pv=1.0, exported=3.0, discharged=2.0)])
check("export beyond the solar is battery", (round(odd.solar_to_grid, 2), round(odd.battery_to_grid, 2)), (1.0, 2.0))

print("\n== windows")
friday = datetime(2026, 9, 18, 19, 0)
check("daily is the previous 24 hours", [d.isoformat() for d in window_for("daily", friday)],
      ["2026-09-17T19:00:00", "2026-09-18T19:00:00"])
check("a late run snaps to the five-minute boundary",
      [d.isoformat() for d in window_for("daily", datetime(2026, 9, 18, 19, 3, 27))],
      ["2026-09-17T19:00:00", "2026-09-18T19:00:00"])
check("sunset at 19:47 reports up to 19:45",
      window_for("daily", datetime(2026, 9, 18, 19, 47))[1].isoformat(), "2026-09-18T19:45:00")
check("a daily report is one day", days_between(*window_for("daily", friday)), 1.0)
monday = datetime(2026, 9, 21, 8, 0)
check("weekly is the Monday-Sunday just finished",
      [d.date().isoformat() for d in window_for("weekly", monday)], ["2026-09-14", "2026-09-21"])
check("weekly from a Sunday still covers the same week",
      [d.date().isoformat() for d in window_for("weekly", datetime(2026, 9, 20, 8, 0))], ["2026-09-07", "2026-09-14"])
check("weekly is labelled Mon-Sun", span_label("weekly", *window_for("weekly", monday)), "14 Sep - 20 Sep")
check("monthly is the calendar month just finished",
      [d.date().isoformat() for d in window_for("monthly", datetime(2026, 10, 1, 8))], ["2026-09-01", "2026-10-01"])
check("March reports February, not a 30-day slice",
      [d.date().isoformat() for d in window_for("monthly", datetime(2027, 3, 1, 8))], ["2027-02-01", "2027-03-01"])
check("a week is seven days", days_between(*window_for("weekly", monday)), 7.0)
check("a month is its length in days", days_between(*window_for("monthly", datetime(2027, 3, 1, 8))), 28.0)
check("part days count by the clock", days_between(datetime(2026, 9, 18, 10), datetime(2026, 9, 18, 22)), 0.5)
check("January reports the previous December",
      [d.date().isoformat() for d in window_for("monthly", datetime(2027, 1, 1, 8))], ["2026-12-01", "2027-01-01"])

print("\n== monthly asked for mid-month: the last 30 days")
mid = window_for("monthly", datetime(2026, 10, 23, 14, 37))
check("mid-month is the 30 full days to midnight", [d.isoformat() for d in mid],
      ["2026-09-23T00:00:00", "2026-10-23T00:00:00"])
check("labelled by first and last day", span_label("monthly", *mid), "23 Sep - 22 Oct")
check("thirty days long", days_between(*mid), 30.0)
check("a run of days, not a month", is_rolling("monthly", *mid), True)
on_first = window_for("monthly", datetime(2026, 11, 1, 7, 30))
check("on the 1st it is the calendar month again", [d.date().isoformat() for d in on_first], ["2026-10-01", "2026-11-01"])
check("and named as a month", span_label("monthly", *on_first), "October 2026")
check("a calendar month is not rolling", is_rolling("monthly", *on_first), False)
on_31st = window_for("monthly", datetime(2026, 10, 31, 9))
check("on the 31st it starts on the 1st but is still 30 days",
      ([d.date().isoformat() for d in on_31st], is_rolling("monthly", *on_31st), span_label("monthly", *on_31st)),
      (["2026-10-01", "2026-10-31"], True, "1 Oct - 30 Oct"))
check("early March reaches back across February",
      span_label("monthly", *window_for("monthly", datetime(2027, 3, 2, 8))), "31 Jan - 1 Mar")
london = ZoneInfo("Europe/London")
dst = window_for("monthly", datetime(2026, 11, 10, 10, tzinfo=london))
check("across the clock change it is still midnight to midnight",
      [d.isoformat() for d in dst], ["2026-10-11T00:00:00+01:00", "2026-11-10T00:00:00+00:00"])
check("and still 30 days", days_between(*dst), 30.0)
check("weekly is never rolling", is_rolling("weekly", *window_for("weekly", monday)), False)

print("\n== message")
text = plain(render(t, "daily", "Thu 17 Sep 19:00 - Fri 18 Sep 19:00", arbitrage=0.32,
                    peak=peak_text("daily", 3812.0, datetime(2026, 9, 18, 12, 40))))
check("header and span", text.splitlines()[:2],
      ["SOLAR & BATTERY REPORT", "Last 24 hours (Thu 17 Sep 19:00 - Fri 18 Sep 19:00)"])
check("earnings block",
      "💷 Total earnings\n£2.03 house load saved by solar & battery\n+£0.39 exported\n"
      "-£0.16 imported into the battery\n= £2.26"
      in text, True)
check("solar section with the peak",
      "Generated 12.4 kWh, with a power peak of 3.8 kW at 12:40\n"
      "6.6 to the house, 4.0 into the battery, 1.8 exported at 12.0p for £0.22" in text, True)
check("battery section",
      "Charged 4.6 kWh: 4.0 from solar, 0.6 imported at 26.4p for £0.16\n"
      "Supplied 2.5 kWh: 1.1 to the house, 1.4 exported at 12.0p for £0.17\n"
      "Net +2.1 kWh, stored for later or lost in the battery" in text, True)
check("headings are bold, emoji inside",
      all(f"<b>{html.escape(h, quote=False)}</b>" in render(t, "daily", "x", arbitrage=0.32) for h in
          ("SOLAR & BATTERY REPORT", "💷 Total earnings", "☀️ Solar", "🔋 Battery", "🏠 House", "⚡ Grid",
           "🧾 Bill")), True)
check("house section",
      "Used 8.1 kWh, 95% from solar & battery, 7.7 kWh worth £2.03\n"
      "6.6 straight from solar, 1.1 from the battery, 0.4 imported at 26.4p for £0.11" in text, True)
# £0.216 from solar and £0.168 from the battery round to £0.22 and £0.17, so the
# export prints as their sum, £0.39, not the £0.38 the raw total rounds to.
check("grid section", "⚡ Grid\n3.2 kWh exported at 12.0p for £0.39: 1.8 from solar, 1.4 from the battery\n"
      "1.0 kWh imported at 26.4p for £0.27: 0.4 to the house, 0.6 into the battery" in text, True)
check("bill without a standing charge", "🧾 Bill\nBill total -£0.12: £0.27 imported, -£0.39 exported\n" in text, True)
billed = plain(render(t, "daily", "x", standing=0.4242))
check("bill with one", "Bill total £0.30: £0.27 imported, -£0.39 exported, £0.42 standing charge" in billed, True)
check("the standing charge stays out of the earnings", section(billed, "💷 Total earnings"),
      section(text, "💷 Total earnings"))
invariants("standing charge", billed)
check("arbitrage is included, not added", "£0.32 gained from energy arbitrage, included in the total above" in text, True)
check("sections in order", [text.index(e) for e in "💷☀🔋🏠⚡🧾📈"] == sorted(text.index(e) for e in "💷☀🔋🏠⚡🧾📈"), True)
invariants("normal day", text)
adds_up("normal day", text)

check("weekly peak names the day", peak_text("weekly", 4100.0, datetime(2026, 9, 17, 12)), "4.1 kW on Thu 17 Sep")
check("no peak without a reading", peak_text("daily", None, None), None)
check("no peak on a zero-watt period", peak_text("daily", 0.0, datetime(2026, 9, 18, 12)), None)
check("no peak clause when there is none", "power peak" in render(t, "daily", "x"), False)

# 24 Sep's battery: 4.64 kWh from solar and 0.13 from the grid is 4.77, which
# rounds to 4.8 - but the parts round to 4.6 and 0.1. The total is the parts' sum.
edge = plain(render(summarise([Bucket(pv=4.64, charged=4.77, imported=0.13, import_rate=RATE)]), "daily", "x"))
check("a total is the sum of its rounded parts", "Charged 4.7 kWh: 4.6 from solar, 0.1 imported at 26.4p for £0.03" in edge, True)
adds_up("rounding edge", edge)

quiet = plain(render(summarise([Bucket(pv=5.0, charged=3.0, import_rate=RATE)]), "daily", "x"))
check("an all-solar charge says so", "Charged 3.0 kWh, all from solar" in quiet, True)
check("nothing imported reads as nothing", "0.0 kWh imported for £0.00\n" in quiet, True)
check("an idle battery says so", "Supplied nothing" in quiet, True)
check("no imported term when nothing was imported", "imported" in section(quiet, "💷 Total earnings"), False)
check("stored energy is explained", "Net +3.0 kWh, stored for later" in quiet, True)
adds_up("idle battery", quiet)
drained = plain(render(summarise([Bucket(discharged=3.0, import_rate=RATE)]), "daily", "x"))
check("energy stored earlier is explained",
      "Net -3.0 kWh, ran on energy stored earlier, counted now it's used" in drained, True)
check("a balanced battery says only that", "\nNet 0.0 kWh\n" in plain(render(summarise(
    [Bucket(pv=2.0, charged=2.0, import_rate=RATE), Bucket(discharged=2.0, import_rate=RATE)]), "daily", "x")), True)
adds_up("drained", drained)

no_battery = plain(render(summarise([Bucket(pv=4.0, imported=1.0, exported=1.5, import_rate=RATE, export_rate=EXPORT)]),
                          "daily", "x", has_battery=False))
check("no battery section without battery entities", "🔋" in no_battery, False)
check("without a battery, imports all go to the house", "1.0 kWh imported at 26.4p for £0.26, all to the house" in plain(
    render(summarise([Bucket(pv=4.0, exported=1.5, import_rate=RATE, export_rate=EXPORT),
                      Bucket(imported=1.0, import_rate=RATE)]), "daily", "x", has_battery=False)), True)
check("coverage says solar alone", "% from solar, " in no_battery, True)
check("no battery in the title or the earnings", ("SOLAR REPORT" in no_battery, "saved by solar\n" in no_battery), (True, True))
adds_up("no battery", no_battery)
invariants("no battery", no_battery)

trade_text = plain(render(trade, "daily", "x"))
check("a trade shows the sale on the battery line", "Supplied 4.5 kWh: 0.0 to the house, 4.5 exported at " in trade_text, True)
adds_up("trade", trade_text)
invariants("trade", trade_text)

check("no arbitrage section when not configured", "📈" in render(t, "daily", "x"), False)
check("a gated planner says why", "£0.00 - the controller is watching, not controlling" in
      render(t, "daily", "x", arbitrage=0.0, arbitrage_note="the controller is watching, not controlling"), True)
check("a loss is included too", "£0.41 lost to energy arbitrage, included" in render(t, "daily", "x", arbitrage=-0.41), True)
check("footnote when estimated",
      "No rates were recorded for this period, so all of it was priced at an estimated rate."
      in render(summarise([Bucket(pv=1.0)]), "daily", "x"), True)
check("and how much when only part is",
      f"{mixed.unpriced_buckets * 5} min of this period had no recorded rate" in render(mixed, "daily", "x"), True)
seven = summarise([Bucket(pv=0.1, import_rate=RATE)] + [Bucket(pv=0.1)] * 93)
check("a daily gap reads in hours and minutes",
      "7 h 45 min of this period had no recorded rate" in render(seven, "daily", "x"), True)
week = summarise([Bucket(pv=0.1, import_rate=RATE)] + [Bucket(pv=0.1)] * 76)
check("a weekly gap reads in days and hours",
      "3 days 4 h of this period had no recorded rate" in render(week, "weekly", "x"), True)
check("no footnote when every bucket has a rate", "<i>" in render(t, "daily", "x"), False)
check("a negative total prints as -£", _message._money("£", -0.12), "-£0.12")
for period in ("daily", "weekly", "monthly"):
    msg = render(t, period, "x", arbitrage=0.32)
    invariants(period, msg)
    adds_up(period, msg)

print("\n== peak charge, daily")
START, END = datetime(2026, 9, 27, 18, 55), datetime(2026, 9, 28, 18, 55)


def on(day, hour, minute):
    return datetime(2026, 9, day, hour, minute)


# The readings level_history() hands over: the level carried over from before
# the period, timed at its start, then every change.
check("full at 14:15 and again from 15:50: the first time",
      first_peak([(START, 62.0), (on(28, 9, 0), 80.0), (on(28, 14, 15), 100.0), (on(28, 15, 5), 99.0),
                  (on(28, 15, 50), 100.0), (on(28, 16, 10), 97.0)], START), (100.0, on(28, 14, 15)))
check("full as the period began and again later: when it got back there",
      first_peak([(START, 100.0), (on(27, 19, 40), 98.0), (on(28, 14, 15), 100.0)], START), (100.0, on(28, 14, 15)))
check("full only as the period began: no time",
      first_peak([(START, 100.0), (on(27, 19, 40), 98.0), (on(28, 13, 0), 90.0)], START), (100.0, None))
check("the same level after an unavailable gap is not a new peak",
      first_peak([(START, 100.0), (on(27, 20, 1), 100.0), (on(28, 9, 0), 95.0)], START), (100.0, None))
check("nothing before the period: its first reading can be the peak",
      first_peak([(on(28, 10, 0), 70.0), (on(28, 11, 0), 60.0)], START), (70.0, on(28, 10, 0)))
check("a fractional level", first_peak([(START, 50.0), (on(28, 12, 30), 87.34), (on(28, 12, 35), 87.3)], START),
      (87.34, on(28, 12, 30)))
check("nothing recorded", first_peak([], START), None)

check("the day the report was sent: just the time", charge_text(100.0, on(28, 14, 15), END),
      "100%, first reached at 14:15")
check("the evening before: with the day", charge_text(100.0, on(27, 23, 30), END),
      "100%, first reached at 23:30 on Sun")
check("a period ending at midnight belongs to the day before",
      charge_text(100.0, on(27, 14, 15), datetime(2026, 9, 28, 0, 0)), "100%, first reached at 14:15")
check("only there as the period began", charge_text(100.0, None, END), "100%, already reached when the period began")
check("a decimal only when there is one", charge_text(87.34, on(28, 12, 30), END), "87.3%, first reached at 12:30")
check("no reading, no line", charge_text(None, None, END), None)

full = plain(render(t, "daily", "x", charge=charge_text(100.0, on(28, 14, 15), END)))
check("the peak charge closes the battery section", section(full, "🔋 Battery").splitlines()[-1],
      "Peak charge 100%, first reached at 14:15")
check("no peak charge line without a reading", "Peak charge" in plain(render(t, "daily", "x")), False)
check("nor without a battery section",
      "Peak charge" in render(t, "daily", "x", has_battery=False, charge="100%, first reached at 14:15"), False)
invariants("peak charge", full)
adds_up("peak charge", full)

print("\n== what was stored, and what was lost")
# Charged minus supplied is not what was stored. Over September the battery
# took 177.2 kWh and gave back 155.3, ending where it began: the 21.9 kWh
# difference is loss, which the Net line used to call "stored for later".
CAP = 15.7
month = summarise([Bucket(pv=177.2, charged=177.2, import_rate=RATE),
                   Bucket(discharged=155.3, import_rate=RATE)])


def level_line(totals, levels, capacity=CAP):
    msg = plain(render(totals, "monthly", "x", levels=levels, capacity=capacity))
    adds_up(f"levels {levels}", msg)
    return section(msg, "🔋 Battery").splitlines()[-1]


check("a month that ends where it began stored nothing",
      level_line(month, (3.0, 3.0)), "Level 3% → 3%: nothing stored; 21.9 kWh lost in the battery")
check("what is still in the battery is kept apart from the loss",
      level_line(month, (3.0, 41.0)), "Level 3% → 41%: 6.0 kWh stored for later, counted when it's used; 15.9 lost in the battery")
check("a period that ran the battery down",
      level_line(summarise([Bucket(pv=0.5, charged=0.5, import_rate=RATE), Bucket(discharged=9.5, import_rate=RATE)]),
                 (80.0, 20.0)), "Level 80% → 20%: ran on 9.4 kWh stored earlier, counted now it's used; 0.4 lost in the battery")
check("never more stored than went in and stayed",
      level_line(summarise([Bucket(pv=2.0, charged=2.0, import_rate=RATE)]), (20.0, 40.0)),
      "Level 20% → 40%: 2.0 kWh stored for later, counted when it's used")
check("a level that fell further than came out is loss too",
      level_line(summarise([Bucket(discharged=2.0, import_rate=RATE)]), (40.0, 20.0)),
      "Level 40% → 20%: ran on 3.1 kWh stored earlier, counted now it's used; 1.1 lost in the battery")
check("but never less drawn than came out",
      level_line(summarise([Bucket(discharged=2.0, import_rate=RATE)]), (40.0, 30.0)),
      "Level 40% → 30%: ran on 2.0 kWh stored earlier, counted now it's used")
check("without the capacity it does not pretend to know",
      section(plain(render(month, "monthly", "x", levels=(3.0, 3.0))), "🔋 Battery").splitlines()[-1],
      "Net +21.9 kWh, stored for later or lost in the battery")

print("\n== Octopoints, under the bill")
pts = plain(render(t, "weekly", "x", points=(1396.0, 352.0, None), points_per_pound=800))
check("balance, value and the week's change",
      section(pts, "🐙 Octopoints").strip(), "1,396 points, worth £1.75, +352 this week")
check("after the bill", pts.index("🧾") < pts.index("🐙"), True)
check("a redemption reads as a fall",
      section(plain(render(t, "monthly", "x", points=(600.0, -800.0, None), points_per_pound=800)),
              "🐙 Octopoints").strip(), "600 points, worth £0.75, -800 this month")
check("a 30-day monthly report says so",
      section(plain(render(t, "monthly", "x", points=(600.0, 120.0, None), points_per_pound=800, rolling=True)),
              "🐙 Octopoints").strip(), "600 points, worth £0.75, +120 in the last 30 days")
check("and is headed Last 30 days",
      plain(render(t, "monthly", "23 Sep - 22 Oct", rolling=True)).splitlines()[1], "Last 30 days (23 Sep - 22 Oct)")
check("a calendar month keeps its heading",
      plain(render(t, "monthly", "September 2026")).splitlines()[1], "Last month (September 2026)")
check("recording that began inside the period says since when",
      section(plain(render(t, "weekly", "x", points=(1396.0, 4.0, datetime(2026, 10, 2, 14)), points_per_pound=800)),
              "🐙 Octopoints").strip(), "1,396 points, worth £1.75, +4 since 2 Oct")
check("no value outside pounds",
      section(plain(render(t, "weekly", "x", currency="€", points=(1396.0, 352.0, None))),
              "🐙 Octopoints").strip(), "1,396 points, +352 this week")
check("no section without points", "🐙" in plain(render(t, "weekly", "x")), False)
invariants("octopoints", pts)
adds_up("octopoints", pts)

print("\n== prices from the source's own schedule")
# Predbat's Octopus sensors moved to the 16:00 peak price at 16:05-16:10; their
# schedule says 16:00. Predbat's own rates list each change instead.
SLOTS = {"rates": [{"start": "2026-10-08T15:30:00+0100", "end": "2026-10-08T16:00:00+0100", "value_inc_vat": 0.098},
                   {"start": "2026-10-08T16:00:00+0100", "end": "2026-10-08T16:30:00+0100", "value_inc_vat": 0.286},
                   "not a slot"]}
at = lambda hh, mm, ss=0: datetime(2026, 10, 8, hh - 1, mm, ss, tzinfo=_tz.utc)  # BST is UTC+1
check("a slot's price from its first second", scheduled_price(SLOTS, at(16, 0)), 0.286)
check("and the one before up to its last", scheduled_price(SLOTS, at(15, 59, 59)), 0.098)
check("nothing outside the schedule", scheduled_price(SLOTS, at(17, 0)), None)
check("a slot without an offset is not compared",
      scheduled_price({"rates": [{"start": "2026-10-08T16:00:00", "end": "2026-10-08T16:30:00", "value_inc_vat": 1}]}, at(16, 10)), None)
CHANGES = {"results": {"2026-10-08T00:00:00+0100": 24.25, "2026-10-08T16:00:00+0100": 33.96,
                       "2026-10-08T19:00:00+0100": 24.25, "2026-10-09T02:00:00+0100": 14.56}}
check("changes: the latest one before now", scheduled_price(CHANGES, at(16, 0)), 33.96)
check("changes: between two", scheduled_price(CHANGES, at(20, 15)), 24.25)
check("changes: not before the first", scheduled_price(CHANGES, datetime(2026, 10, 7, 12, tzinfo=_tz.utc)), None)
check("changes: not past the last, which may only be where the list ends",
      scheduled_price(CHANGES, datetime(2026, 10, 9, 3, tzinfo=_tz.utc)), None)
check("no schedule", scheduled_price({"friendly_name": "x"}, at(16, 0)), None)

print("\n== negative and zero prices")
# Octopus Agile goes negative: importing is paid for. The term keeps its meaning
# and flips its sign, rather than printing "--£0.10".
paid = plain(render(summarise([Bucket(imported=2.0, charged=2.0, import_rate=-0.05)]), "daily", "x"))
check("paid to import reads +£ in the earnings", "\n+£0.10 imported into the battery\n= £0.10" in paid, True)
check("and a negative price on the battery line", "2.0 imported at -5.0p for -£0.10" in paid, True)
invariants("paid to import", paid)
adds_up("paid to import", paid)
dumped = plain(render(summarise([Bucket(pv=2.0, exported=2.0, import_rate=0.25, export_rate=-0.02)]), "daily", "x"))
check("charged to export reads -£", ("\n-£0.04 exported\n" in dumped, "= -£0.04" in dumped), (True, True))
invariants("charged to export", dumped)
adds_up("charged to export", dumped)
free = plain(render(summarise([Bucket(pv=1.0, imported=1.0, import_rate=0.0)]), "daily", "x"))
check("a free import still counts in the kWh", "1.0 imported at 0.0p for £0.00" in free, True)
adds_up("free import", free)

print("\n== tables, for Telegram")
# The report for Mon 2 Nov 19:00 - Tue 3 Nov 19:00, from its own flows and money.
nov3 = Totals(pv=3.4, imported=22.1, exported=14.3, charged=21.2, discharged=18.7, house=8.7,
              solar_to_house=1.7, solar_to_battery=1.4, solar_to_grid=0.3, battery_to_house=4.7,
              battery_to_grid=14.0, grid_to_house=2.3, grid_to_battery=19.8,
              home_value=2.08, export_value=3.92, solar_export_value=0.0585, battery_export_value=3.864,
              house_cost=0.3864, battery_cost=1.8810, priced_buckets=288)
NOV3_END = datetime(2026, 11, 3, 19, 0)
nov3_tables = render_tables(nov3, "daily", "Mon 2 Nov 19:00 - Tue 3 Nov 19:00", standing=0.42,
                            peak="2.5 kW at 10:40", charge_peak=(100.0, datetime(2026, 11, 3, 11, 34)),
                            low=(2.0, datetime(2026, 11, 2, 21, 33)), end=NOV3_END,
                            levels=(18.0, 16.0), capacity=15,
                            previous=Comparison(", 7-day average", earnings=3.9071, bill=-0.8749, solar=4.64,
                                                house=9.06, spread=0.1715))
check("a real day, as tables", nov3_tables, """<b>SOLAR &amp; BATTERY REPORT</b>
Last 24 hours (Mon 2 Nov 19:00 - Tue 3 Nov 19:00)

<b>💷 Total earnings</b><pre>House load saved  +£2.08
  6.4 kWh at 32.5p
Exported          +£3.92
Battery charging  -£1.88
                  ──────
Earnings           £4.12
  vs £3.91, 7-day average</pre>

<b>🧾 Bill</b><pre>Imported           £2.27
  22.1 kWh at 10.3p
Exported          -£3.92
  14.3 kWh at 27.4p
Standing charge    £0.42
                  ──────
Bill              -£1.23
  vs -£0.87, 7-day average</pre>

<b>⚡ Energy</b><pre>kWh    House  Batt  Grid Total
Solar    1.7   1.4   0.3   3.4
Batt     4.7     –  14.0  18.7
Grid     2.3  19.8     –  22.1
Total    8.7  21.2  14.3</pre>

☀️ Solar: generated 3.4 kWh (vs 4.6 kWh, 7-day average) with a power peak of 2.5 kW at 10:40
🔋 Battery: charged 21.2 kWh, discharged 18.7 kWh, full at 11:34
🔄 1.2 cycles (18.7 kWh out of a 15 kWh battery)
🌡️ About 2.8 kWh lost in charging and discharging (round trip about 87%)
🏠 House load: 8.7 kWh (vs 9.1 kWh, 7-day average)
🏠 74% of the house ran on solar &amp; battery

<b>💱 Grid prices</b><pre>Grid         kWh  p/kWh      £
Import      22.1   10.3   2.27
 house       2.3   16.8   0.39
 battery    19.8    9.5   1.88
Export      14.3   27.4   3.92
 solar       0.3   19.5   0.06
 battery    14.0   27.6   3.86</pre>

💹 Bought at 9.5p, sold at 27.6p: an 18.1p spread (vs 17.2p, 7-day average)""")
widest = max(len(line) for block in re.findall(r"<pre>(.*?)</pre>", nov3_tables, re.S)
             for line in html.unescape(block).splitlines())
check("every table fits a phone, 30 characters", widest <= _message.TABLE_WIDTH, True)
check("Energy and Grid prices are the same width, so their blocks line up",
      [max(len(line) for line in html.unescape(block).splitlines())
       for block in re.findall(r"<pre>(.*?)</pre>", nov3_tables, re.S)[2:]], [30, 30])
check("the sentences say the same", ("= £4.12" in render(nov3, "daily", "x", standing=0.42),
                                     "Bill total -£1.23" in render(nov3, "daily", "x", standing=0.42)),
      (True, True))

plain_tables = plain(render_tables(nov3, "daily", "x"))
check("no capacity: no cycles and no losses", ("🔄" in plain_tables, "🌡️" in plain_tables), (False, False))
check("no peak: what the battery took in and gave out", line_with(plain_tables, "🔋"),
      "🔋 Battery: charged 21.2 kWh, discharged 18.7 kWh")
check("nothing to compare with: no 'vs'", " vs " in plain_tables, False)
check("each money line's kWh and price on a line under it",
      [line for line in plain_tables.splitlines() if line.startswith("  ") and line.strip()[0].isdigit()],
      ["  6.4 kWh at 32.5p", "  22.1 kWh at 10.3p", "  14.3 kWh at 27.4p"])
check("no peak: generation alone", "\n☀️ Solar: generated 3.4 kWh\n" in plain_tables, True)
check("no standing charge: none in the bill", "Standing" in plain_tables, False)
check("a peak short of full says so",
      line_with(plain(render_tables(nov3, "daily", "x", charge_peak=(87.5, datetime(2026, 11, 3, 13, 5)),
                                    end=NOV3_END)), "🔋"),
      "🔋 Battery: charged 21.2 kWh, discharged 18.7 kWh, peak 87.5% at 13:05")
check("a peak only there as the period began is left out",
      line_with(plain(render_tables(nov3, "daily", "x", levels=(100.0, 40.0), charge_peak=(100.0, None),
                                    low=(40.0, None), end=NOV3_END)), "🔋"),
      "🔋 Battery: charged 21.2 kWh, discharged 18.7 kWh")
check("a weekly peak names its day",
      "with a power peak of 3.8 kW on Thu 17 Sep\n" in plain(render_tables(nov3, "weekly", "x",
                                                                           peak="3.8 kW on Thu 17 Sep")), True)
dear = Totals(**{**nov3.__dict__, "battery_export_value": 0.98})
check("selling for less than it cost says so",
      "💹 Bought at 9.5p, sold at 7.0p: 2.5p less than it cost" in plain(render_tables(dear, "daily", "x")), True)
check("an 8p spread, a 9.5p one", (_message._article("8.0p"), _message._article("11.2p"),
                                   _message._article("9.5p"), _message._article("110.0p")),
      ("an", "an", "a", "a"))

solo = plain(render_tables(summarise([Bucket(pv=4.0, exported=1.5, import_rate=RATE, export_rate=EXPORT),
                                      Bucket(imported=1.0, import_rate=RATE)]), "daily", "x", has_battery=False))
check("no battery: SOLAR REPORT", solo.splitlines()[0], "SOLAR REPORT")
check("no battery: no battery column, row or charging line",
      ("Batt" in solo, "Battery" in solo, " battery" in solo, "🔋" in solo), (False, False, False, False))
check("no battery: the flows",
      section(solo, "⚡ Energy").splitlines()[1:],
      ["kWh      House    Grid   Total", "Solar      2.5     1.5     4.0",
       "Grid       1.0       –     1.0", "Total      3.5     1.5"])
check("euros: c/kWh and €", section(plain(render_tables(nov3, "daily", "x", currency="€")),
                                    "💱 Grid prices").splitlines()[1], "Grid         kWh  c/kWh      €")
check("no minor unit: whole units per kWh",
      section(plain(render_tables(nov3, "daily", "x", currency="kr")), "💱 Grid prices").splitlines()[2],
      "Import      22.1  0.103   2.27")
weekly_points = plain(render_tables(t, "weekly", "x", arbitrage=0.32, points=(1396.0, 352.0, None),
                                   points_per_pound=800))
check("Octopoints: a highlight, not a section of their own",
      ("<b>🐙" in render_tables(t, "weekly", "x", points=(1396.0, 352.0, None)),
       line_with(weekly_points, "🐙")),
      (False, "🐙 Octopoints: 1,396 points, worth £1.75, +352 this week"))
check("arbitrage comes after the points", weekly_points.index("🐙") < weekly_points.index("📈"), True)
check("a day shows the points only when some were earned",
      ["🐙" in render_tables(t, "daily", "x", points=(1396.0, change, None)) for change in (0.0, 0.4, -50.0, 120.0)],
      [False, False, False, True])
check("a day's points are the last 24 hours'",
      line_with(plain(render_tables(t, "daily", "x", points=(1396.0, 120.0, None), points_per_pound=800)),
                "🐙"),
      "🐙 Octopoints: 1,396 points, worth £1.75, +120 in the last 24 hours")
check("each table a block straight after its heading, no empty line",
      [h for h in ("💷 Total earnings", "🧾 Bill", "⚡ Energy", "💱 Grid prices")
       if f"{h}</b><pre>" not in nov3_tables], [])

print("\n== the stretch before, to compare with")
week = comparison(nov3, True, ", 7-day average", per=7.0, standing=0.42)
check("a day is set against the average day", (round(week.earnings, 4), round(week.solar, 4), round(week.house, 4)),
      (round(4.12 / 7, 4), round(3.4 / 7, 4), round(8.7 / 7, 4)))
check("the bill's standing charge is a day's, not divided again", round(week.bill, 4),
      round((2.27 - 3.92) / 7 + 0.42, 4))
check("the spread is the period's own, not divided", round(week.spread, 4), round(0.276 - 0.095, 4))
check("no grid charging: no spread to compare", comparison(nov3, False, "x").spread, None)
no_spread = plain(render_tables(nov3, "daily", "x", previous=Comparison(", 7-day average", 1.0, 1.0, 1.0, 1.0)))
check("a stretch with no spread leaves the spread alone", line_with(no_spread, "💹"),
      "💹 Bought at 9.5p, sold at 27.6p: an 18.1p spread")
month = Totals(**{k: v * 31 if isinstance(v, float) else v for k, v in nov3.__dict__.items()})
big = render_tables(month, "monthly", "October 2026", standing=13.02,
                    previous=Comparison(" prior 30 days", earnings=-1234.56, bill=-1234.56, solar=99.0,
                                        house=270.0, spread=-0.012))
check("a month of big numbers still fits a phone",
      max(len(line) for block in re.findall(r"<pre>(.*?)</pre>", big, re.S)
          for line in html.unescape(block).splitlines()) <= _message.TABLE_WIDTH, True)
check("a negative spread before", line_with(plain(big), "💹").endswith("(vs -1.2p prior 30 days)"), True)

london = ZoneInfo("Europe/London")
check("daily: the 7 days before, by the clock",
      [d.isoformat() for d in previous_window("daily", datetime(2026, 11, 2, 19, tzinfo=london),
                                              datetime(2026, 11, 3, 19, tzinfo=london))[:2]],
      ["2026-10-26T19:00:00+00:00", "2026-11-02T19:00:00+00:00"])
check("daily: across the clocks going back, still 19:00",
      previous_window("daily", datetime(2026, 10, 27, 19, tzinfo=london),
                      datetime(2026, 10, 28, 19, tzinfo=london))[0].isoformat(), "2026-10-20T19:00:00+01:00")
check("weekly: the week before",
      [d.date().isoformat() for d in previous_window("weekly", datetime(2026, 11, 2), datetime(2026, 11, 9))[:2]]
      + [previous_window("weekly", datetime(2026, 11, 2), datetime(2026, 11, 9))[2]],
      ["2026-10-26", "2026-11-02", " previous week"])
check("monthly: the calendar month before, named",
      [str(x) for x in previous_window("monthly", datetime(2026, 3, 1), datetime(2026, 4, 1))],
      ["2026-02-01 00:00:00", "2026-03-01 00:00:00", " in February"])
check("monthly over 30 days: the 30 before",
      [str(x) for x in previous_window("monthly", datetime(2026, 10, 9), datetime(2026, 11, 8))],
      ["2026-09-09 00:00:00", "2026-10-09 00:00:00", " prior 30 days"])

print("\n== what the battery sold at, by time of day")
battery_sales = _report.battery_sales


def at_hour(hour, **energy):
    return Bucket(start=datetime(2026, 11, 3, hour, 5), import_rate=0.094, **energy)


day = [at_hour(17, discharged=10.0, exported=10.0, export_rate=0.302),
       at_hour(19, discharged=0.4, exported=0.4, export_rate=0.233),
       at_hour(3, discharged=3.7, exported=3.7, export_rate=0.179),
       at_hour(2, imported=19.7, charged=19.7)]
sales = battery_sales(day)
check("each time of day that sold, in clock order",
      [(when, round(kwh, 1), round(value, 3)) for when, kwh, value in sales],
      [("overnight", 3.7, 0.662), ("in the evening", 10.0, 3.02), ("at night", 0.4, 0.093)])
whole = summarise(day)
check("the parts are the whole", (round(sum(k for _, k, _ in sales), 6), round(sum(v for _, _, v in sales), 6)),
      (round(whole.battery_to_grid, 6), round(whole.battery_export_value, 6)))
spread_line = [line for line in plain(render_tables(whole, "daily", "x", sales=sales)).splitlines()
               if line.startswith("💹")][0]
check("dearest first; under a tenth of the export left out", spread_line,
      "💹 Bought at 9.4p, sold at 26.8p on average (30.2p in the evening, 17.9p overnight): a 17.4p spread")
check("one time of day: the average alone",
      "on average" in render_tables(whole, "daily", "x", sales=[("in the evening", whole.battery_to_grid,
                                                                  whole.battery_export_value)]), False)
check("two at the same price: the average alone",
      "on average" in render_tables(whole, "daily", "x", sales=[("in the evening", 7.0, 2.1),
                                                                ("overnight", 7.1, 2.13)]), False)
check("no times of day: the average alone", "on average" in render_tables(whole, "daily", "x"), False)
check("buckets without a time are left out", battery_sales([Bucket(discharged=1.0, exported=1.0, export_rate=0.2)]),
      [])

print("\n== the lowest level")
check("lowest, first reached", first_low([(on(28, 0, 0), 40.0), (on(28, 2, 0), 5.0), (on(28, 3, 0), 9.0),
                                         (on(28, 4, 0), 5.0)], on(28, 0, 0)), (5.0, on(28, 2, 0)))
check("lowest as the period began", first_low([(on(28, 0, 0), 4.0), (on(28, 2, 0), 9.0)], on(28, 0, 0)),
      (4.0, None))
check("no readings, no low", first_low([], on(28, 0, 0)), None)


def tables_agree(label, totals, has_battery, **kw):
    """Every figure in the tables adds up and matches the sentences."""
    text = plain(render(totals, "daily", "x", has_battery=has_battery, **kw))
    tab = plain(render_tables(totals, "daily", "x", has_battery=has_battery, **kw))
    num = r"(-?£?-?\d+\.\d+)"

    def amount(cell):
        return float(cell.replace("£", ""))

    def amounts(heading):
        """A sum block's lines, without the notes under them."""
        return [l for l in section(tab, heading).splitlines()[1:] if not re.match(r"  \S", l)]

    earn = amounts("💷 Total earnings")
    parts = [amount(line.split()[-1]) for line in earn[:-2]]
    check(f"{label}: earnings add up", round(sum(parts), 2), amount(earn[-1].split()[-1]))
    check(f"{label}: and match the sentences", amount(earn[-1].split()[-1]),
          amount(re.search(r"= " + num, text).group(1)))
    bill = amounts("🧾 Bill")
    check(f"{label}: the bill adds up", round(sum(amount(l.split()[-1]) for l in bill[:-2]), 2),
          amount(bill[-1].split()[-1]))
    check(f"{label}: and matches the sentences", amount(bill[-1].split()[-1]),
          amount(re.search(r"Bill total " + num, text).group(1)))

    rows = [line.split() for line in section(tab, "⚡ Energy").splitlines()[2:]]
    cell = lambda c: 0.0 if c == "–" else float(c)
    grid = [[cell(c) for c in row[1:]] for row in rows[:-1]]
    check(f"{label}: each source adds up", [round(sum(r[:-1]), 1) for r in grid], [r[-1] for r in grid])
    check(f"{label}: each destination adds up",
          [round(sum(r[i] for r in grid), 1) for i in range(len(grid[0]) - 1)],
          [float(c) for c in rows[-1][1:]])
    check(f"{label}: solar matches the sentences", grid[0][-1],
          float(re.search(r"Generated (\d+\.\d)", text).group(1)))

    prices = [line.split() for line in section(tab, "💱 Grid prices").splitlines()[2:]]
    if has_battery:
        for top in (0, 3):
            check(f"{label}: grid row {prices[top][0]} adds up",
                  (round(float(prices[top + 1][1]) + float(prices[top + 2][1]), 1),
                   round(amount(prices[top + 1][-1]) + amount(prices[top + 2][-1]), 2)),
                  (float(prices[top][1]), amount(prices[top][-1])))


rng = random.Random(23)
broken = []
for trial in range(200):
    buckets = [Bucket(pv=round(rng.uniform(0, 0.4), 3) * (rng.random() < 0.6),
                      imported=round(rng.uniform(0, 0.3), 3) * (rng.random() < 0.3),
                      exported=round(rng.uniform(0, 0.4), 3) * (rng.random() < 0.3),
                      charged=round(rng.uniform(0, 0.4), 3) * (rng.random() < 0.4),
                      discharged=round(rng.uniform(0, 0.4), 3) * (rng.random() < 0.4),
                      import_rate=rng.choice([0.1529, 0.2547, 0.0, -0.05, None]),
                      export_rate=rng.choice([0.12, 0.2143, -0.01, None]))
               for _ in range(rng.randint(1, 288))]
    battery = rng.random() < 0.8
    if not battery:
        buckets = [Bucket(pv=b.pv, imported=b.imported, exported=b.exported, import_rate=b.import_rate,
                          export_rate=b.export_rate) for b in buckets]
    before = failures
    with contextlib.redirect_stdout(io.StringIO()):
        tables_agree(f"trial {trial}", summarise(buckets, 0.2547, 0.12), battery,
                     standing=rng.choice([None, 0.4242]),
                     levels=rng.choice([None, (20.0, 74.0), (95.0, 12.5)]), capacity=15.7)
    if failures > before:
        broken.append(trial)
check("200 random days: the tables add up and match the sentences", broken, [])

print("\n== prices and HTML")
check("pence for pounds", _message._price("£", 0.33, 2.0), "16.5p")
check("cents for euros", _message._price("€", 0.33, 2.0), "16.5c")
check("a currency with no minor unit", _message._price("kr", 3.3, 2.0), "kr1.650/kWh")
check("never -0.0p", _message._price("£", -0.00001, 1.0), "0.0p")
raw = render(t, "daily", "x")
check("& is escaped for Telegram", ("<b>SOLAR &amp; BATTERY REPORT</b>" in raw, " & " in raw), (True, False))
check("and reads as & once the HTML is removed", "saved by solar & battery" in plain(raw), True)

print("\n== random days: every message adds up, in kWh and in money")
# Quietly: a failure is reported with the seed that produced it.
rng = random.Random(11)
broken = []
for trial in range(300):
    buckets = [Bucket(pv=round(rng.uniform(0, 0.4), 3) * (rng.random() < 0.6),
                      imported=round(rng.uniform(0, 0.3), 3) * (rng.random() < 0.3),
                      exported=round(rng.uniform(0, 0.4), 3) * (rng.random() < 0.3),
                      charged=round(rng.uniform(0, 0.4), 3) * (rng.random() < 0.4),
                      discharged=round(rng.uniform(0, 0.4), 3) * (rng.random() < 0.4),
                      import_rate=rng.choice([0.1529, 0.2547, 0.3566, 0.0, -0.05, None]),
                      export_rate=rng.choice([0.12, 0.2143, -0.01, None]))
               for _ in range(rng.randint(1, 288))]
    msg = render(summarise(buckets, 0.2547, 0.12), rng.choice(["daily", "weekly"]), "x",
                 charge=rng.choice([None, "100%, first reached at 14:15"]),
                 standing=rng.choice([None, 0.4242, 2.9694]),
                 levels=rng.choice([None, (3.0, 3.0), (20.0, 74.0), (95.0, 12.5)]), capacity=15.7)
    before = failures
    with contextlib.redirect_stdout(io.StringIO()):
        invariants(f"trial {trial}", msg)
        adds_up(f"trial {trial}", msg)
    if failures > before:
        broken.append(trial)
check("300 random days add up", broken, [])

print("\n== the inverter's loss")
inverter_losses, add_totals = _report.inverter_losses, _report.add_totals
fields = [f.name for f in _report.fields(Totals)]


def same(a, b):
    """Every field equal, to a micro-unit."""
    return [name for name in fields if abs(getattr(a, name) - getattr(b, name)) > 1e-9]


# One night's five minutes at 4.5 kW into the battery's counter: 5.2 kW from
# the grid, of which the house really used 120 W.
night = Bucket(imported=5.2 / 12, charged=4.5 / 12, import_rate=0.094)
raw_night = summarise([night])
moved = inverter_losses(raw_night, 0.92)
check("as measured, the house took the conversion loss", round(raw_night.house * 12000), 700)
check("at 92% the charging loss moves to the battery",
      round((raw_night.house - moved.house) * 12000), round(4500 * (1 / 0.92 - 1)))
check("what was drawn for the battery is what its counter saw, over the efficiency",
      round(moved.grid_to_battery * 12000), round(4500 / 0.92))
check("its cost moves with it, at the rate it was bought at",
      round(moved.battery_cost / moved.grid_to_battery, 4), 0.094)
check("the inverter loss is recorded", round(moved.inverter_loss * 12000), 391)
check("no efficiency leaves the totals as they are", same(inverter_losses(raw_night, None), raw_night), [])
check("100% leaves them as they are", same(inverter_losses(raw_night, 1.0), raw_night), [])

# The evening: 2 kW out of the battery's counter, the house getting 92% of it.
evening = Bucket(discharged=2.0 / 12, import_rate=0.3453)
raw_evening = summarise([evening])
lit = inverter_losses(raw_evening, 0.92)
check("discharging, the house got the efficiency's share",
      round(lit.battery_to_house * 12000), round(2000 * 0.92))
check("and only that is valued as house load saved",
      round(lit.home_value, 6), round(2.0 / 12 * 0.92 * 0.3453, 6))
exporting = summarise([Bucket(discharged=5.2 / 12, exported=4.5 / 12, import_rate=0.094, export_rate=0.2)])
sold = inverter_losses(exporting, 0.92)
check("an export is measured at the meter, so it stays", (
      round(sold.battery_to_grid, 9), round(sold.export_value, 9)),
      (round(exporting.battery_to_grid, 9), round(exporting.export_value, 9)))



def realistic(rng):
    """A bucket as a real system records it: a house drawing something, the
    battery charging from the grid with the conversion loss in the import,
    or discharging with the house taking at least the loss - so no single
    bucket meets the limit."""
    house = rng.uniform(0.005, 0.05)
    mode = rng.choice(["charge", "discharge", "export", "solar"])
    rate = rng.choice([0.094, 0.3453, 0.0])
    if mode == "charge":
        charged = rng.uniform(0.05, 0.4)
        return Bucket(imported=house + charged * 1.2, charged=charged, import_rate=rate, export_rate=0.15)
    if mode == "discharge":
        return Bucket(discharged=house * 1.2, import_rate=rate, export_rate=0.15)
    if mode == "export":
        sold = rng.uniform(0.05, 0.4)
        return Bucket(discharged=(sold + house) * 1.2, exported=sold, import_rate=rate, export_rate=0.25)
    pv = rng.uniform(0, 0.3)
    return Bucket(pv=pv, imported=max(house - pv, 0), exported=max(pv - house, 0), import_rate=rate,
                  export_rate=0.15)


rng = random.Random(31)
exact = []
for trial in range(200):
    buckets = [realistic(rng) for _ in range(rng.randint(1, 288))]
    efficiency = rng.choice([0.85, 0.92, 0.95, 0.99])
    whole = inverter_losses(summarise(buckets), efficiency)
    parts = add_totals(*(inverter_losses(summarise([b]), efficiency) for b in buckets))
    if diff := same(whole, parts):
        exact.append((trial, diff))
check("a whole period corrected at once is the sum of its buckets corrected", exact, [])

rng = random.Random(23)
negative, bill_moved, earnings_off = [], [], []
for trial in range(400):
    buckets = [Bucket(pv=round(rng.uniform(0, 0.4), 3) * (rng.random() < 0.5),
                      imported=round(rng.uniform(0, 0.45), 3) * (rng.random() < 0.5),
                      exported=round(rng.uniform(0, 0.4), 3) * (rng.random() < 0.3),
                      charged=round(rng.uniform(0, 0.4), 3) * (rng.random() < 0.4),
                      discharged=round(rng.uniform(0, 0.45), 3) * (rng.random() < 0.4),
                      import_rate=rng.choice([0.094, 0.3453, 0.0, -0.05, None]),
                      export_rate=rng.choice([0.12, 0.2143, -0.01, None]))
               for _ in range(rng.randint(1, 288))]
    efficiency = rng.choice([0.85, 0.92, 0.95, 0.99])
    raw = summarise(buckets, 0.2547, 0.12)
    whole = inverter_losses(raw, efficiency)
    if min(whole.house, whole.grid_to_house, whole.battery_to_house) < -1e-9:
        negative.append(trial)
    if (abs((whole.house_cost + whole.battery_cost - whole.export_value)
            - (raw.house_cost + raw.battery_cost - raw.export_value)) > 1e-9
            or abs((whole.grid_to_house + whole.grid_to_battery) - (raw.grid_to_house + raw.grid_to_battery)) > 1e-9):
        bill_moved.append(trial)
    if abs(round(whole.house - (whole.solar_to_house + whole.battery_to_house + whole.grid_to_house), 9)) > 1e-9:
        earnings_off.append(trial)
check("never takes the house below nothing", negative, [])
check("the bill, the import and the export never change", bill_moved, [])
check("the house is still solar + battery + grid", earnings_off, [])

# Five hours of it: 60 buckets.
whole_night = inverter_losses(summarise([night] * 60), 0.92)
check("the sentences say what was moved", line_with(plain(render(whole_night, "daily", "x", efficiency=92)), "2.0 kWh"),
      "2.0 kWh lost in the inverter (92% efficient), counted with the battery, not the house")
check("the tables do too", line_with(plain(render_tables(whole_night, "daily", "x", efficiency=92)), "🔌"),
      "🔌 2.0 kWh lost in the inverter (92% efficient), counted with the battery, not the house")
check("nothing said without an efficiency", "inverter" in render(summarise([night] * 60), "daily", "x"), False)
check("nor when the loss rounds to nothing", "inverter" in render(moved, "daily", "x", efficiency=92), False)

rng = random.Random(29)
broken = []
for trial in range(300):
    buckets = [Bucket(pv=round(rng.uniform(0, 0.4), 3) * (rng.random() < 0.6),
                      imported=round(rng.uniform(0, 0.45), 3) * (rng.random() < 0.4),
                      exported=round(rng.uniform(0, 0.4), 3) * (rng.random() < 0.3),
                      charged=round(rng.uniform(0, 0.4), 3) * (rng.random() < 0.4),
                      discharged=round(rng.uniform(0, 0.4), 3) * (rng.random() < 0.4),
                      import_rate=rng.choice([0.094, 0.3453, 0.0, -0.05, None]),
                      export_rate=rng.choice([0.12, 0.2143, -0.01, None]))
               for _ in range(rng.randint(1, 288))]
    efficiency = rng.choice([85, 92, 95])
    totals = inverter_losses(summarise(buckets, 0.2547, 0.12), efficiency / 100)
    msg = render(totals, rng.choice(["daily", "weekly"]), "x", efficiency=efficiency,
                 standing=rng.choice([None, 0.4242]),
                 levels=rng.choice([None, (20.0, 74.0), (95.0, 12.5)]), capacity=15.0)
    before = failures
    with contextlib.redirect_stdout(io.StringIO()):
        invariants(f"trial {trial}", msg)
        adds_up(f"trial {trial}", msg)
    if failures > before:
        broken.append(trial)
check("300 random days with an efficiency still add up", broken, [])

print()
if failures:
    print(f"{failures} check(s) failed")
    sys.exit(1)
print("Solar & Battery reports checks passed")
