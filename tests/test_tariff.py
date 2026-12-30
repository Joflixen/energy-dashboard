from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from app import tariff
from app.core import Gateway
from app.main import app, state
from tests.test_feedback import gateway, settings  # noqa: F401

ZONE = ZoneInfo('Australia/Sydney')
SCHEDULE = {
    'currency': {'code': 'AUD'},
    'single_rate': {'rate': 0.24, 'sell': 0.05},
    'seasons': [{'start': '1/1', 'days': [{'days': 'Sun,Mon,Tue,Wed,Thu,Fri,Sat', 'periods': [
        {'start': 420, 'rate': 0.3700000047683716}, {'start': 1200, 'rate': 0.24}]}]}]}


def test_day_segments_wrap_the_last_period_past_midnight():
    assert tariff.day_segments(SCHEDULE, date(2026, 3, 2)) == [(0, 420, .24), (420, 1200, .37), (1200, 1440, .24)]
    assert tariff.day_segments(SCHEDULE, date(2026, 3, 2), 'sell') == [(0, 1440, .05)]
    overnight = tariff.bands(SCHEDULE, date(2026, 3, 2), 2, ZONE)[2]
    assert (overnight[0].hour, overnight[1].day, overnight[1].hour) == (20, 3, 7)


def test_standard_zone_ignores_daylight_saving():
    zone = tariff.standard_zone(ZONE, 2026)
    assert datetime(2026, 1, 1, tzinfo=zone).utcoffset() == timedelta(hours=10)
    assert tariff.standard_zone(ZoneInfo('America/New_York'), 2026).utcoffset(None) == timedelta(hours=-5)


def test_costs_use_the_local_rate_and_report_coverage():
    since = datetime(2026, 3, 2, tzinfo=ZONE)
    rows = [(datetime(2026, 3, 2, hour, tzinfo=ZONE).timestamp(), 3600000, 7200000, 60, 36000000, 7200000)
            for hour in (6, 7)]
    result = tariff.costs(SCHEDULE, rows, ZONE, since, since + timedelta(minutes=4))
    assert result == {'import_kwh': 2, 'export_kwh': 4, 'cost': .61, 'credit': .2,
                      'produced_value': 6.1, 'consumed_value': 1.22, 'coverage': .5}
    assert tariff.costs(SCHEDULE, [], ZONE, since, since) is None


def test_configured_feed_in_applies_only_when_the_gateway_supplies_none():
    schedule, supplied = tariff.with_feed_in(SCHEDULE, .04)
    assert supplied and schedule is SCHEDULE
    none = {'single_rate': {'rate': .24, 'sell': 0.0}, 'seasons_sell': []}
    schedule, supplied = tariff.with_feed_in(none, .04)
    assert not supplied
    assert tariff.day_segments(schedule, date(2026, 3, 2), 'sell') == [(0, 1440, .04)]
    assert tariff.day_segments(schedule, date(2026, 3, 2)) == [(0, 1440, .24)]


def test_billing_start_follows_the_cycle_length_and_short_months():
    assert tariff.billing_end(date(2026, 12, 9), 1, 9) == date(2027, 1, 8)
    assert tariff.billing_end(date(2026, 2, 28), 1, 31) == date(2026, 3, 30)
    start = tariff.billing_start
    assert start(date(2026, 3, 8), 1, 9, 10) == date(2026, 2, 9)
    assert start(date(2026, 3, 9), 1, 9, 10) == date(2026, 3, 9)
    assert start(date(2026, 1, 8), 3, 9, 10) == date(2025, 10, 9)
    assert start(date(2026, 1, 8), 2, 9, 1) == date(2025, 11, 9)
    assert start(date(2026, 2, 28), 1, 31, 1) == date(2026, 2, 28)


def test_tariff_route_costs_recorded_samples_and_skips_gaps(settings, monkeypatch):
    async def resource(self, name):
        assert name == 'tariff'
        return {'tariff': {'single_rate': {'rate': 0.5, 'sell': 0}}}

    async def read(self):
        raise RuntimeError('offline')
    monkeypatch.setattr(Gateway, 'get_resource', resource)
    monkeypatch.setattr(Gateway, 'read', read)
    with TestClient(app) as client:
        assert client.get('/api/tariff').json() == {'available': False}
        assert client.post('/api/gateways', json=gateway()).status_code == 201
        now = datetime.now(timezone.utc)
        # Twenty seconds at 3.6 kW, then a two-hour gap that must not be costed.
        for offset in (7220, 7200, 0):
            state['db'].execute('INSERT INTO samples VALUES (?,?,?,?,?,?,?)',
                                ('primary', (now - timedelta(seconds=offset)).isoformat(), 1800, 3600, 3600, 0, 50))
        result = client.get('/api/tariff').json()
        assert (result['rate'], result['currency'], result['until']) == (.5, None, None)
        assert (result['seven_days']['import_kwh'], result['seven_days']['cost']) == (.02, .01)
        # A cycle that started yesterday holds all of the samples above.
        yesterday = datetime.now(timezone.utc) - timedelta(days=1)
        assert client.put('/api/settings', json={'billing_day': yesterday.day}).status_code == 200
        bill = client.get('/api/billing').json()
        assert bill['start'] == yesterday.date().isoformat()
        assert (round(bill['consumed_kwh'], 3), round(bill['produced_kwh'], 3), bill['cost']) == (.02, .01, .01)
        # A configured zone replaces the browser's, with or without daylight saving.
        assert client.put('/api/settings', json={'timezone': 'Australia/Brisbane'}).status_code == 200
        assert client.get('/api/tariff?tz=UTC').json()['bands'][0]['start'].endswith('+10:00')
        assert client.put('/api/settings', json={'timezone': 'Australia/Sydney', 'auto_dst': False}).status_code == 200
        assert client.get('/api/tariff').json()['bands'][0]['start'].endswith('+10:00')
