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


def test_costs_use_the_local_rate_and_report_coverage():
    since = datetime(2026, 3, 2, tzinfo=ZONE)
    rows = [(datetime(2026, 3, 2, hour, tzinfo=ZONE).timestamp(), 3600000, 7200000, 60) for hour in (6, 7)]
    result = tariff.costs(SCHEDULE, rows, ZONE, since, since + timedelta(minutes=4))
    assert result == {'import_kwh': 2, 'export_kwh': 4, 'cost': .61, 'credit': .2, 'coverage': .5}
    assert tariff.costs(SCHEDULE, [], ZONE, since, since) is None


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
                                ('primary', (now - timedelta(seconds=offset)).isoformat(), 0, 0, 3600, 0, 50))
        result = client.get('/api/tariff').json()
        assert (result['rate'], result['currency'], result['until']) == (.5, None, None)
        assert (result['seven_days']['import_kwh'], result['seven_days']['cost']) == (.02, .01)
