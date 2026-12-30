"""Read-only interpretation of the gateway's /admin/lib/tariff schedule."""
import math
from calendar import monthrange
from datetime import datetime, time, timedelta, timezone

WEEKDAYS = ('Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun')


def _rate(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        return None
    # The gateway reports 32-bit floats such as 0.3700000047683716.
    return round(value, 4)


def _season(seasons, date):
    dated = []
    for season in seasons:
        try:
            month, day = (int(part) for part in season['start'].split('/'))
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
        dated.append(((month, day), season))
    dated.sort(key=lambda item: item[0])
    if not dated:
        return None
    # Before the first start date of the year, the last season is still running.
    started = [season for start, season in dated if start <= (date.month, date.day)]
    return started[-1] if started else dated[-1][1]


def standard_zone(zone, year):
    """The zone's offset without daylight saving, for when automatic adjustment is off."""
    return timezone(min(datetime(year, month, 1, tzinfo=zone).utcoffset() for month in (1, 7)))


def billing_start(today, months, day, month):
    """First day of the current cycle; cycles are `months` long and line up with `day`/`month`."""
    for back in range(months + 1):
        year, index = divmod(today.year * 12 + today.month - 1 - back, 12)
        if (index + 1 - month) % months:
            continue
        # A cycle starting on the 31st begins on the last day of a shorter month.
        start = today.replace(year=year, month=index + 1, day=min(day, monthrange(year, index + 1)[1]))
        if start <= today:
            return start


def billing_end(start, months, day):
    """Last day of the cycle that begins on `start`."""
    year, index = divmod(start.year * 12 + start.month - 1 + months, 12)
    following = start.replace(year=year, month=index + 1, day=min(day, monthrange(year, index + 1)[1]))
    return following - timedelta(days=1)


def with_feed_in(tariff, fallback):
    """Return (tariff, from_gateway); `fallback` is the sell rate when the gateway supplies none."""
    single = tariff.get('single_rate')
    single = single if isinstance(single, dict) else {}
    seasonal = [period.get('rate') for season in tariff.get('seasons_sell') or []
                for days in season.get('days') or [] for period in days.get('periods') or []]
    if any(_rate(rate) for rate in [single.get('sell'), *seasonal]):
        return tariff, True
    return {**tariff, 'single_rate': {**single, 'sell': fallback}, 'seasons_sell': []}, False


def day_segments(tariff, date, key='rate'):
    """Return (start_minute, end_minute, rate) covering one local day; key is 'rate' or 'sell'."""
    seasons = tariff.get('seasons' if key == 'rate' else 'seasons_sell')
    season = _season(seasons, date) if isinstance(seasons, list) else None
    periods = []
    if season:
        for days in season.get('days') or []:
            if WEEKDAYS[date.weekday()] in str(days.get('days', '')).split(','):
                for period in days.get('periods') or []:
                    start, rate = period.get('start'), _rate(period.get('rate'))
                    if isinstance(start, int) and 0 <= start < 1440 and rate is not None:
                        periods.append((start, rate))
                break
    if not periods:
        single = tariff.get('single_rate')
        rate = _rate(single.get(key)) if isinstance(single, dict) else None
        return [] if rate is None else [(0, 1440, rate)]
    periods.sort()
    # Each period runs until the next one starts; the last one wraps past midnight.
    if periods[0][0] > 0:
        periods.insert(0, (0, periods[-1][1]))
    ends = [start for start, _ in periods[1:]] + [1440]
    return [(start, end, rate) for (start, rate), end in zip(periods, ends)]


def _local(date, minute, zone):
    if minute >= 1440:
        date, minute = date + timedelta(days=1), 0
    return datetime.combine(date, time(minute // 60, minute % 60), zone)


def bands(tariff, first, days, zone):
    """Import rate bands as (start, end, rate), merging neighbours that share a rate."""
    result = []
    for offset in range(days):
        date = first + timedelta(days=offset)
        for start, end, rate in day_segments(tariff, date):
            begin, finish = _local(date, start, zone), _local(date, end, zone)
            if result and result[-1][2] == rate and result[-1][1] == begin:
                result[-1] = (result[-1][0], finish, rate)
            else:
                result.append((begin, finish, rate))
    return result


def costs(tariff, minutes, zone, since, now):
    """Total (epoch, import_ws, export_ws, seconds, solar_ws, load_ws) minute rows from `since` to `now`.

    Produced and consumed energy are valued at the import rate in force at the time.
    """
    cache = {}
    imported = exported = cost = credit = covered = produced = consumed = 0.0
    for epoch, import_ws, export_ws, seconds, solar_ws, load_ws in minutes:
        if epoch < since.timestamp():
            continue
        local = datetime.fromtimestamp(epoch, zone)
        minute = local.hour * 60 + local.minute
        rates = []
        for key in ('rate', 'sell'):
            if (local.date(), key) not in cache:
                cache[local.date(), key] = day_segments(tariff, local.date(), key)
            rates.append(next((rate for start, end, rate in cache[local.date(), key] if start <= minute < end), 0))
        imported += import_ws / 3600000
        exported += export_ws / 3600000
        cost += import_ws / 3600000 * rates[0]
        credit += export_ws / 3600000 * rates[1]
        produced += solar_ws / 3600000 * rates[0]
        consumed += load_ws / 3600000 * rates[0]
        covered += seconds
    if not covered:
        return None
    elapsed = now.timestamp() - since.timestamp()
    return {'import_kwh': round(imported, 3), 'export_kwh': round(exported, 3),
            'cost': round(cost, 2), 'credit': round(credit, 2),
            'produced_value': round(produced, 2), 'consumed_value': round(consumed, 2),
            'coverage': min(1.0, round(covered / elapsed, 3)) if elapsed > 0 else 1.0}
