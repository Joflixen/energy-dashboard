import asyncio
import threading
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core import Gateway, RESOURCES
from app.main import app


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.delenv('CONFIG_PATH', raising=False)
    monkeypatch.setenv('DB_PATH', str(tmp_path / 'samples.db'))

    async def offline(self):
        raise RuntimeError('Gateway unavailable')

    monkeypatch.setattr(Gateway, 'read', offline)


def gateway(**changes):
    return dict({'id': 'primary', 'host': '192.168.1.50', 'token': 'private-test-key',
                 'type': 'iq_gateway', 'site_meter': True, 'verify_tls': False}, **changes)


def test_setup_persists_without_exposing_key(settings):
    with TestClient(app) as client:
        assert client.get('/').status_code == 200
        assert client.get('/').headers['cache-control']=='no-cache'
        assert client.get('/static/app.js').headers['cache-control']=='no-cache'
        assert 'setup' in client.get('/api/live').json()['errors']
        response = client.post('/api/gateways', json=gateway())
        assert response.status_code == 201
        for path in ('/api/gateways', '/api/live', '/api/health'):
            assert 'private-test-key' not in client.get(path).text
        assert 'private-test-key' not in response.text
        assert client.get('/api/gateways').json()['gateways'][0]['host'] == '192.168.1.50'
    with TestClient(app) as client:
        assert client.get('/api/gateways').json()['gateways'][0]['id'] == 'primary'
        response = client.put('/api/gateways/primary', json=gateway(host='192.168.1.51', token=''))
        assert response.status_code == 200
        assert client.get('/api/gateways').json()['gateways'][0]['host'] == '192.168.1.51'
    with TestClient(app) as client:
        from app.main import state
        assert state['gateways'][0]['token'] == 'private-test-key'
        assert client.delete('/api/gateways/primary').status_code == 204
        assert client.get('/api/gateways').json()['gateways'] == []
        assert 'setup' in client.get('/api/live').json()['errors']


def test_validation_and_single_site_meter(settings):
    with TestClient(app) as client:
        assert client.post('/api/gateways', json=gateway(host='https://invalid')).status_code == 400
        assert client.post('/api/gateways', json=gateway(token='')).status_code == 400
        assert client.post('/api/gateways', json=gateway(id='setup')).status_code == 400
        assert client.post('/api/gateways', json=gateway()).status_code == 201
        assert client.post('/api/gateways', json=gateway()).status_code == 409
        assert client.post('/api/gateways', json=gateway(id='secondary', host='2001:db8::1')).status_code == 201
        configured = client.get('/api/gateways').json()['gateways']
        assert [(g['id'], g['site_meter']) for g in configured] == [('primary', False), ('secondary', True)]
        assert client.put('/api/gateways/missing', json=gateway(token='')).status_code == 404
        assert client.delete('/api/gateways/missing').status_code == 404
        assert client.post('/api/gateways', content='not json', headers={'Content-Type': 'text/plain'}).status_code == 415


def test_changes_are_polled_without_restart(tmp_path, monkeypatch):
    monkeypatch.delenv('CONFIG_PATH', raising=False)
    monkeypatch.setenv('DB_PATH', str(tmp_path / 'samples.db'))
    called = threading.Event()
    tokens = []

    async def read(self):
        tokens.append(self.config['token'])
        called.set()
        return dict(gateway_id=self.config['id'], timestamp='2026-01-01T00:00:00Z', solar_w=100,
                    load_w=50, grid_w=-50, battery_w=None, battery_soc=None, battery_capacity_kwh=None)

    monkeypatch.setattr(Gateway, 'read', read)
    with TestClient(app) as client:
        assert client.post('/api/gateways', json=gateway()).status_code == 201
        assert called.wait(2)
        assert tokens[-1] == 'private-test-key'
        called.clear()
        assert client.put('/api/gateways/primary', json=gateway(token='replacement')).status_code == 200
        assert called.wait(2)
        assert tokens[-1] == 'replacement'
        live = client.get('/api/live').json()
        assert live['load_w'] == 50
        assert live['flow_status'] == 'estimated'
        assert live['flow_routes'] == ['solar-home', 'solar-grid']
        assert client.delete('/api/gateways/primary').status_code == 204
        assert client.get('/api/live').json()['load_w'] is None


@pytest.mark.parametrize('content,message', [
    ('site: [', 'Unable to read or parse'),
    ('poll_seconds: 0', 'poll_seconds'),
])
def test_invalid_config_keeps_ui_available(settings, tmp_path, monkeypatch, content, message):
    config = tmp_path / 'config.yaml'
    config.write_text(content)
    monkeypatch.setenv('CONFIG_PATH', str(config))
    with TestClient(app) as client:
        assert client.get('/').status_code == 200
        assert message in client.get('/api/live').json()['errors']['configuration']
        assert client.get('/api/history').status_code == 200


def test_legacy_gateways_are_not_imported(settings, tmp_path, monkeypatch):
    config = tmp_path / 'config.yaml'
    config.write_text('site: Test site\ngateways:\n  - id: legacy\n    token_env: LEGACY_TOKEN\n')
    monkeypatch.setenv('CONFIG_PATH', str(config))
    with TestClient(app) as client:
        assert client.get('/api/live').json()['site'] == 'Test site'
        assert client.get('/api/gateways').json()['gateways'] == []


def test_database_failure_keeps_ui_available(settings, tmp_path, monkeypatch):
    monkeypatch.setenv('DB_PATH', str(tmp_path / 'missing' / 'samples.db'))
    with TestClient(app) as client:
        assert client.get('/').status_code == 200
        assert 'database' in client.get('/api/live').json()['errors']
        assert client.get('/api/history').status_code == 503
        assert client.post('/api/gateways', json=gateway()).status_code == 503


def test_gateway_reports_http_status_and_sends_stored_key():
    async def run():
        requests = []
        def respond(request):
            requests.append(request)
            return httpx.Response(401)
        connector = Gateway(gateway())
        await connector.client.aclose()
        connector.client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        try:
            with pytest.raises(RuntimeError) as error:
                await connector.read()
            assert all(request.headers['Authorization'] == 'Bearer private-test-key' for request in requests)
            assert '/ivp/livedata/status: HTTP 401' in str(error.value)
            assert '/production.json: HTTP 401' in str(error.value)
            assert 'private-test-key' not in str(error.value)
        finally:
            await connector.close()
    asyncio.run(run())


def test_documented_gateway_resources():
    async def run():
        requests=[]
        def respond(request):
            requests.append(request)
            if request.url.path=='/info':
                return httpx.Response(200, content=b'<envoy_info><device><sn>123</sn><pn>abc</pn><software>D7</software></device></envoy_info>')
            return httpx.Response(200, json={'sample':True})
        connector=Gateway(gateway())
        await connector.client.aclose()
        connector.client=httpx.AsyncClient(transport=httpx.MockTransport(respond))
        try:
            for name,(path,_) in RESOURCES.items():
                result=await connector.get_resource(name)
                assert requests[-1].url.path==path
                assert ('authorization' in requests[-1].headers)==(name!='system')
                if name=='system':
                    assert result=={'serial_number':'123','part_number':'abc','software':'D7'}
                else:
                    assert result=={'sample':True}
        finally:
            await connector.close()
    asyncio.run(run())


def test_gateway_data_route_and_errors(settings, monkeypatch):
    async def resource(self, name):
        if name=='grid': raise RuntimeError('/ivp/meters/gridReading: HTTP 403')
        return {'wattsNow':321}
    monkeypatch.setattr(Gateway,'get_resource',resource)
    with TestClient(app) as client:
        assert client.post('/api/gateways',json=gateway()).status_code==201
        response=client.get('/api/gateways/primary/data/production')
        assert response.json()=={'gateway_id':'primary','resource':'production','data':{'wattsNow':321}}
        assert client.get('/api/gateways/primary/data/grid').status_code==502
        assert client.get('/api/gateways/primary/data/other').status_code==404
        assert client.get('/api/gateways/missing/data/live').status_code==404


def test_24_hour_history_is_not_limited_to_5000_samples(settings):
    from app.main import state
    with TestClient(app) as client:
        assert client.post('/api/gateways',json=gateway()).status_code==201
        assert client.post('/api/gateways',json=gateway(id='secondary',site_meter=False)).status_code==201
        now=datetime.now(timezone.utc)
        old=(now-timedelta(hours=23)).replace(second=0,microsecond=0)
        rows=[('primary',(now-timedelta(seconds=i*10)).isoformat(),100,200,30,None,None) for i in range(6001)]
        rows.extend([('primary',old.isoformat(),1000,2000,300,None,None),
                     ('secondary',old.isoformat(),50,999,999,None,None),
                     ('primary',(now-timedelta(hours=25)).isoformat(),8888,None,None,None,None)])
        state['db'].executemany('INSERT INTO samples VALUES (?,?,?,?,?,?,?)',rows)
        state['db'].commit()
        response=client.get('/api/history?hours=24')
        assert response.status_code==200
        history=response.json()
        assert history['site_meter']=='primary'
        assert set(history['solar_sources'])=={'primary','secondary'}
        assert any(row['solar_w']==1000 for row in history['samples'])
        assert not any(row['solar_w']==8888 for row in history['samples'])
        assert len(history['samples'])<6001
        assert client.get('/api/history?hours=169').status_code==400


def test_chart_range_persists_and_rejects_invalid_values(settings):
    with TestClient(app) as client:
        assert client.get('/api/settings').json()=={'chart_range_hours':24}
        assert client.put('/api/settings',json={'chart_range_hours':168}).json()=={'chart_range_hours':168}
        assert client.put('/api/settings',json={'chart_range_hours':25}).status_code==400
        assert client.put('/api/settings',json={'chart_range_hours':True}).status_code==400
    with TestClient(app) as client:
        assert client.get('/api/settings').json()=={'chart_range_hours':168}


def test_history_uses_finer_recent_intervals(settings):
    from app.main import state
    with TestClient(app) as client:
        assert client.post('/api/gateways',json=gateway()).status_code==201
        now=datetime.now(timezone.utc)
        recent=datetime.fromtimestamp((int(now.timestamp())//30)*30-90,timezone.utc)
        old=datetime.fromtimestamp((int(now.timestamp())//300)*300-600,timezone.utc)
        rows=[('primary',t.isoformat(),v,10,5,None,None) for t,v in [
            (recent,100),(recent+timedelta(seconds=10),300),(old,400),(old+timedelta(seconds=10),600)]]
        state['db'].executemany('INSERT INTO samples VALUES (?,?,?,?,?,?,?)',rows)
        state['db'].commit()
        samples=client.get('/api/history?hours=1').json()['samples']
        assert any(row['interval_seconds']==30 and row['solar_w']==200 for row in samples)
        assert any(row['interval_seconds']==300 and row['solar_w']==500 for row in samples)


def test_history_identifies_battery_source_without_mixing_gateways(settings, monkeypatch):
    from app.main import state
    with TestClient(app) as client:
        assert client.post('/api/gateways',json=gateway()).status_code==201
        assert client.post('/api/gateways',json=gateway(id='secondary',site_meter=False)).status_code==201
        old=datetime.fromtimestamp((int(datetime.now(timezone.utc).timestamp())//300)*300-1200,timezone.utc)
        rows=[('secondary',old.isoformat(),100,10,5,0,0),
              ('secondary',(old+timedelta(seconds=10)).isoformat(),100,10,5,0,100)]
        state['db'].executemany('INSERT INTO samples VALUES (?,?,?,?,?,?,?)',rows)
        state['db'].commit()
        history=client.get('/api/history?hours=1').json()
        assert history['battery_source']=='secondary'
        assert any(row['gateway_id']=='secondary' and row['battery_soc']==50 for row in history['samples'])
        state['db'].execute('INSERT INTO samples VALUES (?,?,?,?,?,?,?)',
                            ('primary',old.isoformat(),100,10,5,0,25))
        state['db'].commit()
        assert client.get('/api/history?hours=1').json()['battery_source'] is None
        monkeypatch.setattr('app.main.battery_record',lambda records:{'gateway_id':'primary'})
        assert client.get('/api/history?hours=1').json()['battery_source']=='primary'


def test_energy_summary_uses_documented_meters(settings, monkeypatch):
    async def read(self):
        return dict(gateway_id=self.config['id'],timestamp=datetime.now(timezone.utc).isoformat(),
                    solar_w=500,load_w=600,grid_w=100,battery_w=-50,battery_soc=50,battery_capacity_kwh=None)
    async def resource(self,name):
        if name=='energy':
            return {'production':{'pcu':{'wattHoursToday':2000}},
                    'consumption':{'eim':{'wattHoursToday':3000}}}
        if name=='consumption':
            return [{'reportType':'total-consumption','cumulative':{'whDlvdCum':9999}},
                    {'reportType':'net-consumption','cumulative':{'whDlvdCum':4000,'whRcvdCum':5000}}]
        if name=='devices':
            return {'devices':[{'device_type':13,'dev_info':{'capacity':8000}}]}
        raise RuntimeError('Unexpected resource')
    monkeypatch.setattr(Gateway,'read',read)
    monkeypatch.setattr(Gateway,'get_resource',resource)
    with TestClient(app) as client:
        assert client.post('/api/gateways',json=gateway()).status_code==201
        from app.main import state
        state['latest']['primary']={'battery_soc':50}
        response=client.get('/api/energy-summary')
        assert response.status_code==200
        result=response.json()
        assert result=={'produced_wh':2000,'consumed_wh':3000,'imported_wh':4000,'exported_wh':5000,
                        'stored_wh_estimate':4000,'errors':[]}


def test_energy_summary_reports_unavailable_resources(settings, monkeypatch):
    async def resource(self,name):
        raise RuntimeError('/test: HTTP 403')
    monkeypatch.setattr(Gateway,'get_resource',resource)
    with TestClient(app) as client:
        assert client.post('/api/gateways',json=gateway()).status_code==201
        result=client.get('/api/energy-summary').json()
        assert result['produced_wh'] is None and result['imported_wh'] is None
        assert any('HTTP 403' in error for error in result['errors'])
