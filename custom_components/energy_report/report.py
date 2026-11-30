"""Turn a period's energy statistics into a priced summary.

Nothing in this module imports Home Assistant. Everything here is arithmetic over
a list of buckets, so the tests can exercise it directly.

WHAT "TOTAL EARNINGS" MEANS

What the house's energy would have cost at the rates of the time, minus what was
actually paid to the grid, net of export income:

    house load     everything the house got from solar and from the battery,
                   each kWh at the import rate in force when it was used
    exported       everything sold to the grid, solar or battery, at the export
                   rate in force when it went
    imported       what was paid to charge the battery from the grid

Battery energy is valued once, when it is used or sold - never when it goes in.
Valuing it on the way in as well would count the same kWh twice. A day that
fills the battery therefore earns less than one that empties it; the value
arrives in whichever report covers the day the energy comes back out.

A trade - charging cheap, selling or using dear - needs no term of its own: the
sale lands in exported (or house load), the purchase in imported, and the
difference is the gain, with the round-trip loss already paid for.

WHY BUCKET BY BUCKET

Two things are wrong if worked out over a whole period:

1. Where the energy went. Over a day the house used 7.4 kWh and solar made 9.4,
   which says nothing about the 4.0 kWh the battery supplied overnight. In each
   bucket, house load is what the counters say it must have been - solar +
   import + discharge - export - charge - and the flows are split from there.

2. What it was worth. An Octopus saving session lifts the import rate for one
   hour; a half-hourly tariff moves it all day. Each kWh is priced at the rate
   recorded for its own bucket.

THE INVERTER'S LOSS

A battery's counters usually sit on its own side of the inverter: what went
into the cells and what came out of them. The grid meter is on the other side.
So the energy the inverter loses converting - several percent each way - is in
none of the counters, and the house load, being whatever the counters leave
over, takes it all: a house drawing 120 W overnight reads 500 W while the
battery charges at 4.5 kW. inverter_losses() moves an estimate of it, from a
configured efficiency, out of the house and into the battery: the grid energy
the battery's charging really took, and the battery output that never reached
the house. What was paid does not change; who used it does.
"""

from __future__ import annotations

from dataclasses import dataclass, fields, replace
from datetime import datetime

__all__ = ["Bucket", "Totals", "add_totals", "battery_sales", "choose_fallback", "first_peak",
           "inverter_losses", "sales_by_time", "sales_parts", "scheduled_price", "summarise"]


@dataclass(frozen=True)
class Bucket:
    """One statistics bucket. Energies in kWh, rates in currency units per kWh.

    A rate of None means none was recorded for this bucket - normally a period
    that predates the rate sensors. summarise() uses the supplied fallback and
    counts the bucket as unpriced so the caller can say so.
    """

    pv: float = 0.0
    imported: float = 0.0
    exported: float = 0.0
    charged: float = 0.0
    discharged: float = 0.0
    import_rate: float | None = None
    export_rate: float | None = None
    # When the bucket began, in local time, for splitting a period by time of
    # day. None where it is not known.
    start: datetime | None = None
    # How long it covers, in seconds: 300 for five-minute statistics, 3600
    # for hourly. 0 where it is not known.
    seconds: int = 0


@dataclass
class Totals:
    """Energy and money over the whole period."""

    pv: float = 0.0
    imported: float = 0.0
    exported: float = 0.0
    charged: float = 0.0
    discharged: float = 0.0
    house: float = 0.0

    solar_to_house: float = 0.0
    solar_to_battery: float = 0.0
    solar_to_grid: float = 0.0
    battery_to_house: float = 0.0
    battery_to_grid: float = 0.0
    grid_to_house: float = 0.0
    grid_to_battery: float = 0.0
    # Noise inside a single bucket, kept apart so it cannot pose as a real flow:
    # the battery charging and discharging in the same five minutes, and the
    # meter importing and exporting a few watt-hours as it hunts around zero.
    battery_churn: float = 0.0
    grid_hunting: float = 0.0

    home_value: float = 0.0
    export_value: float = 0.0
    # export_value split by where the energy came from.
    solar_export_value: float = 0.0
    battery_export_value: float = 0.0
    house_cost: float = 0.0
    battery_cost: float = 0.0
    # Everything the battery discharged, each kWh at the import rate of its
    # bucket: what inverter_losses() needs to price the discharging loss
    # exactly, whatever the efficiency, from totals added up long before.
    discharge_value: float = 0.0

    priced_buckets: int = 0
    unpriced_buckets: int = 0

    # Set only by inverter_losses(), never recorded: the energy it took out of
    # the house load and gave to the battery.
    inverter_loss: float = 0.0

    @property
    def home_supplied(self) -> float:
        """What the house got without buying it: solar directly, plus the battery."""
        return self.solar_to_house + self.battery_to_house

    @property
    def covered(self) -> float:
        """Percentage of house load met without buying it."""
        if self.house <= 0:
            return 0.0
        return min(self.home_supplied / self.house * 100.0, 100.0)

    @property
    def battery_net(self) -> float:
        """Stored energy gained (positive) or spent (negative) over the period."""
        return self.charged - self.discharged

    @property
    def total_earnings(self) -> float:
        """House load saved + exported - imported.

        A planner's savings figure is deliberately not added. It is measured
        against the same solar and load with the battery doing plain
        self-consumption, so it is the part of this total that its decisions
        made. The flows above already contain those decisions.
        """
        return self.home_value + self.export_value - self.battery_cost

    @property
    def estimated(self) -> bool:
        return self.unpriced_buckets > 0

    @property
    def fully_estimated(self) -> bool:
        return self.unpriced_buckets > 0 and self.priced_buckets == 0


def add_totals(*parts: Totals) -> Totals:
    """Totals added field by field: a period from pieces summarised apart."""
    out = Totals()
    for part in parts:
        for f in fields(Totals):
            setattr(out, f.name, getattr(out, f.name) + getattr(part, f.name))
    return out


def _number(value: float | None) -> float:
    """Coerce a possibly-missing statistic to a float. None means no data."""
    if value is None:
        return 0.0
    try:
        result = float(value)
    except (TypeError, ValueError):
        return 0.0
    # A NaN would poison every total it touches and never compare equal to
    # itself, so it is treated as missing rather than propagated.
    return 0.0 if result != result else result


def split(pv: float, imported: float, exported: float, charged: float,
          discharged: float) -> dict[str, float]:
    """Where one bucket's energy went.

    Every counter closes exactly: solar = to house + to battery + to grid,
    battery out = to house + to grid + churn, battery in = from solar + from
    grid + churn, export = from solar + from battery + hunting, and the house
    load is solar + battery + grid.
    """
    house = max(pv + imported + discharged - exported - charged, 0.0)
    s2h = min(pv, house)
    s2b = min(pv - s2h, charged)
    s2g = max(min(pv - s2h - s2b, exported), 0.0)
    b2h = min(discharged, house - s2h)
    g2h = max(house - s2h - b2h, 0.0)
    # Battery output the house did not take goes to the grid first. Anything
    # beyond what the export explains went straight back into the battery
    # inside the same bucket - churn, which is neither an export nor a grid
    # charge, and which inflated both before it had a name.
    rest = discharged - b2h
    b2g = max(min(rest, exported - s2g), 0.0)
    b2b = max(rest - b2g, 0.0)
    g2b = max(charged - s2b - b2b, 0.0)
    # Export neither solar nor the battery explains is the meter hunting
    # around zero, a few watt-hours in and straight back out.
    g2g = max(exported - s2g - b2g, 0.0)
    return {"house": house, "s2h": s2h, "s2b": s2b, "s2g": s2g, "b2h": b2h,
            "b2g": b2g, "b2b": b2b, "g2h": g2h, "g2b": g2b, "g2g": g2g}


def summarise(
    buckets: list[Bucket],
    fallback_import_rate: float = 0.0,
    fallback_export_rate: float = 0.0,
) -> Totals:
    """Add up and price a period, bucket by bucket."""
    t = Totals()

    for bucket in buckets:
        pv = _number(bucket.pv)
        imported = _number(bucket.imported)
        exported = _number(bucket.exported)
        charged = _number(bucket.charged)
        discharged = _number(bucket.discharged)

        priced = bucket.import_rate is not None
        ir = _number(bucket.import_rate) if priced else fallback_import_rate
        er = (_number(bucket.export_rate) if bucket.export_rate is not None
              else fallback_export_rate)

        f = split(pv, imported, exported, charged, discharged)

        t.pv += pv
        t.imported += imported
        t.exported += exported
        t.charged += charged
        t.discharged += discharged
        t.house += f["house"]

        t.solar_to_house += f["s2h"]
        t.solar_to_battery += f["s2b"]
        t.solar_to_grid += f["s2g"]
        t.battery_to_house += f["b2h"]
        t.battery_to_grid += f["b2g"]
        t.grid_to_house += f["g2h"]
        t.grid_to_battery += f["g2b"]
        t.battery_churn += f["b2b"]
        t.grid_hunting += f["g2g"]

        t.home_value += (f["s2h"] + f["b2h"]) * ir
        t.export_value += (f["s2g"] + f["b2g"]) * er
        t.solar_export_value += f["s2g"] * er
        t.battery_export_value += f["b2g"] * er
        t.house_cost += f["g2h"] * ir
        t.battery_cost += f["g2b"] * ir
        t.discharge_value += discharged * ir

        if priced:
            t.priced_buckets += 1
        else:
            t.unpriced_buckets += 1

    return t


def inverter_losses(t: Totals, efficiency: float | None) -> Totals:
    """The period with the inverter's estimated loss moved from the house to
    the battery. `efficiency` is a fraction, each way; None, or 1 and above,
    leaves the totals as they are.

    Charging, the battery's counter saw efficiency × what was drawn from the
    grid for it, so the rest of that draw - grid_to_battery × (1/efficiency - 1)
    - was not the house's: it moves from grid_to_house to grid_to_battery, with
    its cost. Discharging, the house got efficiency × what the counter says
    left the battery, so (1 - efficiency) of it comes off battery_to_house and
    the house-load value. Battery export is measured at the meter and stays.

    Both are linear in the bucket totals - the charging loss costs exactly
    (1/efficiency - 1) × battery_cost, the discharging loss is worth exactly
    (1 - efficiency) × discharge_value - so the correction is the same applied
    to a whole period as bucket by bucket, and needs nothing but what the hourly
    record keeps. The only limit is that it never takes more from the house
    than the house was shown to get."""
    if not efficiency or not 0 < efficiency < 1:
        return t
    out = replace(t)
    gain = 1.0 / efficiency - 1.0
    lost = 1.0 - efficiency

    # Each loss and its money scaled down together where the limit binds.
    charging = min(t.grid_to_battery * gain, max(t.grid_to_house, 0.0))
    charging_cost = t.battery_cost * charging / t.grid_to_battery if charging > 0 else 0.0
    discharging = min(t.discharged * lost, max(t.battery_to_house, 0.0))
    discharging_value = t.discharge_value * discharging / t.discharged if discharging > 0 else 0.0

    out.grid_to_house -= charging
    out.grid_to_battery += charging
    out.house_cost -= charging_cost
    out.battery_cost += charging_cost
    out.battery_to_house -= discharging
    out.home_value -= discharging_value
    out.house -= charging + discharging
    out.inverter_loss += charging + discharging
    return out


def first_peak(readings: list[tuple[datetime, float]],
               start: datetime) -> tuple[float, datetime | None] | None:
    """The highest level over a period, and when it was first reached.

    readings are (time, level), oldest first. One timed at start itself is the
    level carried over from before the period: it counts towards the peak, but
    already being there is not reaching it. So a battery full at 14:15, down a
    point, and full again from 15:50 reached its peak at 14:15 - and so did one
    that began the period full, if it was full again at 14:15 after dipping.

    The time is None when the level was at its peak only as the period began
    and never got back there. None overall when there are no readings.
    """
    if not readings:
        return None
    peak = max(level for _, level in readings)
    # Timestamps, not datetimes: a window given to the service can be naive,
    # which cannot be compared with the recorder's aware times.
    began = start.timestamp()
    previous: float | None = None
    for at, level in readings:
        if level == peak and (previous < peak if previous is not None
                              else at.timestamp() > began):
            return peak, at
        previous = level
    return peak, None


# Times of day for the battery's sales, by local clock hour. The evening is
# 16:00 to 19:00, the peak on most time-of-use tariffs.
TIMES_OF_DAY = (
    ("overnight", 0, 7),
    ("in the morning", 7, 12),
    ("in the afternoon", 12, 16),
    ("in the evening", 16, 19),
    ("at night", 19, 24),
)


def battery_sales(buckets: list[Bucket], fallback_import_rate: float = 0.0,
                  fallback_export_rate: float = 0.0) -> list[tuple[str, float, float]]:
    """What the battery exported at each time of day, and what it earned:
    (when, kWh, value), from the same split as summarise(), so the parts add up
    to its battery_to_grid and battery_export_value. Buckets with no start are
    left out; times of day with nothing sold are not listed."""
    return sales_by_time(sales_parts(buckets, fallback_import_rate, fallback_export_rate))


def sales_parts(buckets: list[Bucket], fallback_import_rate: float = 0.0,
                fallback_export_rate: float = 0.0) -> list[tuple[datetime, float, float]]:
    """Each bucket's battery export and what it earned, (start, kWh, value),
    for sales_by_time(). Buckets with no start are left out."""
    parts = []
    for bucket in buckets:
        if bucket.start is not None:
            one = summarise([bucket], fallback_import_rate, fallback_export_rate)
            if one.battery_to_grid > 0:
                parts.append((bucket.start, one.battery_to_grid, one.battery_export_value))
    return parts


def sales_by_time(parts: list[tuple[datetime, float, float]]) -> list[tuple[str, float, float]]:
    """(when, kWh, value) for each time of day, from (start, kWh, value) parts -
    a bucket's or an hour's battery export - in clock order, leaving out the
    times of day with nothing sold."""
    sales = []
    for when, first, last in TIMES_OF_DAY:
        kwh = sum(k for start, k, _ in parts if first <= start.hour < last)
        value = sum(v for start, _, v in parts if first <= start.hour < last)
        if kwh > 0:
            sales.append((when, kwh, value))
    return sales


def first_low(readings: list[tuple[datetime, float]],
              start: datetime) -> tuple[float, datetime | None] | None:
    """The lowest level over a period, and when it was first reached: the
    same rules as first_peak, upside down."""
    found = first_peak([(at, -level) for at, level in readings], start)
    if found is None:
        return None
    level, at = found
    return -level + 0.0, at


def choose_fallback(average: object, configured: object, recorded: list[float | None],
                    live: object, divisor: float = 1.0) -> float:
    """The rate for buckets with no recorded price, in currency units per kWh.

    Never the price showing right now, unless there is nothing else. A daily
    report fires in the evening, which on a time-of-use tariff is the peak and
    can be a saving session on top: on one real day the live rate read ~44p,
    and three-quarters of a day that really cost 26p was valued at it. In order:

      1. the price entity's "average" attribute, if it has one (Predbat does)
      2. the fallback price configured for this entry, if it is not zero
      3. the mean of the rates recorded elsewhere in the same period
      4. the live price, as a last resort

    average, configured and live are in the source's own units and divided by
    divisor; recorded rates have already been normalised.
    """
    divisor = divisor or 1.0

    def number(value: object) -> float | None:
        try:
            result = float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None
        return None if result != result else result

    if (value := number(average)) is not None:
        return value / divisor
    if (value := number(configured)) is not None and value > 0:
        return value / divisor
    seen = [r for r in (number(x) for x in recorded) if r is not None]
    if seen:
        return sum(seen) / len(seen)
    if (value := number(live)) is not None:
        return value / divisor
    return 0.0


def scheduled_price(attributes: dict, now: datetime) -> float | None:
    """The price in force at `now` from a price entity's own schedule, in the
    entity's units, or None if it carries none that covers now.

    A price entity's state changes when its integration next updates it, which
    can be minutes after the price does: Predbat's Octopus sensors moved to the
    16:00 peak export price at 16:05-16:10, and the hourly statistics a weekly
    report reads averaged the old price into the whole hour. The schedule says
    exactly when each price starts. Two shapes are understood:

      rates    a list of slots, {"start", "end", "value_inc_vat"} - Predbat's
               and the Octopus Energy integration's rate sensors
      results  {start: price} at each change - predbat.rates and
               predbat.rates_export, with free and saving sessions applied

    A time without an offset is not compared: it could be any timezone.
    """
    def moment(value: object) -> datetime | None:
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo is not None else None

    def number(value: object) -> float | None:
        try:
            result = float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None
        return None if result != result else result

    rates = attributes.get("rates")
    if isinstance(rates, list):
        for slot in rates:
            if not isinstance(slot, dict):
                continue
            start = moment(slot.get("start", slot.get("valid_from")))
            end = moment(slot.get("end", slot.get("valid_to")))
            if start is not None and end is not None and start <= now < end:
                for key in ("value_inc_vat", "rate", "value"):
                    if (price := number(slot.get(key))) is not None:
                        return price
    results = attributes.get("results")
    if isinstance(results, dict) and results:
        changes = sorted((when, price) for when, price in
                         ((moment(k), number(v)) for k, v in results.items())
                         if when is not None and price is not None)
        # Only a schedule that started before now and runs past it covers now.
        if changes and changes[0][0] <= now < changes[-1][0]:
            return [price for when, price in changes if when <= now][-1]
    return None
