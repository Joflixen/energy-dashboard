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


def test_saved_token_can_be_viewed_and_replaced(settings):
    with TestClient(app) as client:
        assert client.get('/api/gateways/missing/token').status_code == 404
        assert client.post('/api/gateways', json=gateway()).status_code == 201
        response = client.get('/api/gateways/primary/token')
        assert response.json() == {'token': 'private-test-key'}
        assert response.headers['cache-control'] == 'no-store'
        assert client.put('/api/gateways/primary', json=gateway(token='replacement')).status_code == 200
        assert client.get('/api/gateways/primary/token').json() == {'token': 'replacement'}
        assert client.delete('/api/gateways/primary').status_code == 204
        assert client.get('/api/gateways/primary/token').status_code == 404


def test_renaming_gateway_keeps_token_and_history(settings):
    with TestClient(app) as client:
        from app.main import state
        assert client.post('/api/gateways', json=gateway()).status_code == 201
        assert client.post('/api/gateways', json=gateway(id='other', site_meter=False)).status_code == 201
        with state['db'] as db:
            db.execute("INSERT INTO samples(gateway_id) VALUES ('primary')")
            db.execute("INSERT INTO phase_samples(gateway_id) VALUES ('primary')")
        assert client.put('/api/gateways/primary', json=gateway(id='other', token='')).status_code == 409
        assert client.put('/api/gateways/primary', json=gateway(id='bad id', token='')).status_code == 400
        assert client.put('/api/gateways/primary', json=gateway(id='house', token='')).status_code == 200
        assert [g['id'] for g in client.get('/api/gateways').json()['gateways']] == ['house', 'other']
        assert client.get('/api/gateways/house/token').json() == {'token': 'private-test-key'}
        for table in ('samples', 'phase_samples'):
            assert state['db'].execute(f'SELECT DISTINCT gateway_id FROM {table}').fetchall() == [('house',)]


def test_battery_endpoint_uses_battery_gateway_and_reports_errors(settings, monkeypatch):
    async def resource(self,name):
        assert name=='inventory'
        return [{'type':'ENCHARGE','devices':[{'serial_num':'private-device','percentFull':25,
                 'encharge_capacity':5000,'led_status':13,'last_rpt_date':1000}]}]
    monkeypatch.setattr(Gateway,'get_resource',resource)
    with TestClient(app) as client:
        assert client.get('/api/batteries').status_code==503
        assert client.post('/api/gateways',json=gateway()).status_code==201
        from app.main import state
        state['latest']['primary']=dict(gateway_id='primary',battery_soc=25,battery_w=100)
        response=client.get('/api/batteries')
        assert response.status_code==200
        assert response.json()=={'gateway_id':'primary','batteries':[{'soc':25,'state':'discharging','last_reported':1000}],
                                 'stored_wh_estimate':1250,'capacity_wh':5000}
        assert 'private-device' not in response.text

        async def invalid(self,name):
            return {'devices':[]}
        monkeypatch.setattr(Gateway,'get_resource',invalid)
        state['connections'].clear()
        assert client.get('/api/batteries').status_code==502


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
        assert live['flow_power_w'] == {'solar-home': 50, 'solar-grid': 50}
        assert client.delete('/api/gateways/primary').status_code == 204
        assert client.get('/api/live').json()['load_w'] is None


def test_phase_samples_are_recorded_and_scale_uses_five_minute_site_averages(tmp_path, monkeypatch):
    monkeypatch.delenv('CONFIG_PATH', raising=False)
    monkeypatch.setenv('DB_PATH', str(tmp_path / 'samples.db'))
    called = threading.Event()

    async def read(self):
        called.set()
        return dict(gateway_id=self.config['id'],timestamp=datetime.now(timezone.utc).isoformat(),
                    solar_w=0,load_w=3000,grid_w=3000,battery_w=None,battery_soc=None,
                    battery_capacity_kwh=None,phase_load_w={'A':1000,'B':2000,'C':0})

    monkeypatch.setattr(Gateway,'read',read)
    with TestClient(app) as client:
        assert client.post('/api/gateways',json=gateway()).status_code==201
        assert called.wait(2)
        from app.main import state
        # A newly watching dashboard would trigger an extra poll and sample.
        state['viewed']=float('inf')
        now=datetime.now(timezone.utc)
        for _ in range(100):
            if state['db'].execute('SELECT COUNT(*) FROM phase_samples').fetchone()[0]:
                break
            threading.Event().wait(.01)
        assert state['db'].execute('SELECT phase_a_w,phase_b_w,phase_c_w FROM phase_samples').fetchone()==(1000,2000,0)
        rows=[
            ('primary',(now-timedelta(hours=25)).isoformat(),90000,0,0),
            ('secondary',now.isoformat(),90000,0,0),
            ('primary',(now+timedelta(hours=1)).isoformat(),90000,0,0),
        ]
        state['db'].executemany('INSERT INTO phase_samples VALUES (?,?,?,?,?)',rows)
        state['db'].commit()
        live=client.get('/api/live').json()
        assert live['phase_load_w']=={'A':1000,'B':2000,'C':0}
        assert live['phase_peak_w']=={'A':1000,'B':2000,'C':0}
        assert live['phase_scale_w']==2000
        state['db'].execute('INSERT INTO phase_samples VALUES (?,?,?,?,?)',
                            ('primary',(now-timedelta(hours=23)).isoformat(),4000,100,0))
        state['db'].commit()
        assert client.get('/api/live').json()['phase_scale_w']==2000
        # A 0.2kW step must produce exact watt limits.
        assert client.put('/api/settings',json={'phase_increment_kw':0.2}).status_code==200
        assert client.get('/api/live').json()['phase_scale_w']==2000
        state['db'].execute('INSERT INTO phase_samples VALUES (?,?,?,?,?)',
                            ('primary',now.isoformat(),0,4001,0))
        state['db'].commit()
        # The five-minute phase B average is now 3000.5W.
        assert client.get('/api/live').json()['phase_scale_w']==3200
        assert client.get('/api/live').json()['phase_peak_w']=={'A':4000,'B':4001,'C':0}
        assert client.put('/api/settings',json={'phase_increment_kw':0.5}).status_code==200
        assert client.get('/api/live').json()['phase_scale_w']==3500
        assert client.put('/api/settings',json={'phase_increment_kw':1}).status_code==200
        assert client.get('/api/live').json()['phase_scale_w']==4000
        state['db'].execute('DELETE FROM phase_samples WHERE gateway_id=? AND timestamp>=?',
                            ('primary',(now-timedelta(minutes=5)).isoformat()))
        state['db'].commit()
        assert client.get('/api/live').json()['phase_scale_w']==2000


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
        assert client.get('/api/settings').json()=={'chart_range_hours':24,'chart_auto_cycle':False,'chart_cycle_seconds':10,'chart_smoothing':False,'phase_increment_kw':1,'timezone':'auto','auto_dst':True,'billing_months':1,'billing_day':1,'billing_month':1,'feed_in_rate':0}
        saved={'chart_range_hours':168,'chart_auto_cycle':True,'chart_cycle_seconds':7,'chart_smoothing':True,'phase_increment_kw':0.2,'timezone':'Australia/Sydney','auto_dst':False,'billing_months':3,'billing_day':9,'billing_month':10,'feed_in_rate':0.04}
        for invalid in ({'billing_months':4},{'billing_day':0},{'billing_month':13},{'billing_day':True},
                        {'feed_in_rate':-1},{'feed_in_rate':11},{'feed_in_rate':'0.04'}):
            assert client.put('/api/settings',json=invalid).status_code==400
        assert client.put('/api/settings',json=saved).json()==saved
        # The Auto-switch button saves only its own setting.
        assert client.put('/api/settings',json={'chart_auto_cycle':False}).json()=={**saved,'chart_auto_cycle':False}
        assert client.put('/api/settings',json={'chart_auto_cycle':True}).json()==saved
        assert client.put('/api/settings',json={'chart_smoothing':1}).status_code==400
        assert client.put('/api/settings',json={'chart_range_hours':25}).status_code==400
        assert client.put('/api/settings',json={'chart_range_hours':True}).status_code==400
        assert client.put('/api/settings',json={'chart_range_hours':24,'chart_auto_cycle':1}).status_code==400
        for seconds in (0,3601,True,2.5):
            assert client.put('/api/settings',json={'chart_range_hours':24,'chart_cycle_seconds':seconds}).status_code==400
        for increment in (0,2,5,0.3,True,'0.5'):
            assert client.put('/api/settings',json={'chart_range_hours':24,'phase_increment_kw':increment}).status_code==400
        for zone in ('Nowhere/City','America','',None,5):
            assert client.put('/api/settings',json={'timezone':zone}).status_code==400
        assert client.put('/api/settings',json={'auto_dst':1}).status_code==400
        assert client.put('/api/settings',json={'chart_range_hours':6}).json()=={**saved,'chart_range_hours':6}
    with TestClient(app) as client:
        assert client.get('/api/settings').json()=={**saved,'chart_range_hours':6}


def test_invalid_saved_chart_cycle_settings_are_reported(settings):
    from app.main import state
    with TestClient(app):
        state['db'].executemany('INSERT OR REPLACE INTO settings(key,value) VALUES (?,?)',
                                [('chart_auto_cycle','invalid'),('chart_cycle_seconds','0')])
        state['db'].commit()
    with TestClient(app) as client:
        assert client.get('/api/settings').json()=={'chart_range_hours':24,'chart_auto_cycle':False,'chart_cycle_seconds':10,'chart_smoothing':False,'phase_increment_kw':1,'timezone':'auto','auto_dst':True,'billing_months':1,'billing_day':1,'billing_month':1,'feed_in_rate':0}
        assert 'settings' in client.get('/api/live').json()['errors']

def test_legacy_whole_kw_phase_increment_becomes_one(settings):
    from app.main import state
    with TestClient(app):
        state['db'].execute('INSERT OR REPLACE INTO settings(key,value) VALUES (?,?)',('phase_increment_kw','5'))
        state['db'].commit()
    with TestClient(app) as client:
        assert client.get('/api/settings').json()['phase_increment_kw']==1
        assert 'settings' not in client.get('/api/live').json()['errors']


def test_invalid_saved_phase_increment_is_reported(settings):
    from app.main import state
    with TestClient(app):
        state['db'].execute('INSERT OR REPLACE INTO settings(key,value) VALUES (?,?)',('phase_increment_kw','0'))
        state['db'].commit()
    with TestClient(app) as client:
        assert client.get('/api/settings').json()['phase_increment_kw']==1
        assert 'settings' in client.get('/api/live').json()['errors']


def test_existing_five_second_chart_interval_is_preserved(settings):
    with TestClient(app) as client:
        assert client.put('/api/settings',json={'chart_range_hours':24,'chart_cycle_seconds':5}).status_code==200
    with TestClient(app) as client:
        assert client.get('/api/settings').json()['chart_cycle_seconds']==5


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
            return {'production':{'pcu':{'wattHoursToday':2000,'wattHoursSevenDays':12000,'wattHoursLifetime':50000}},
                    'consumption':{'eim':{'wattHoursToday':3000,'wattHoursSevenDays':18000,'wattHoursLifetime':60000}}}
        if name=='consumption':
            return [{'reportType':'total-consumption','cumulative':{'whDlvdCum':9999}},
                    {'reportType':'net-consumption','cumulative':{'whDlvdCum':4000,'whRcvdCum':5000,
                                                                 'apprntPwr':1200,'reactPwr':-100,'pwrFactor':0.9}}]
        if name=='devices':
            return {'devices':[{'device_type':13,'dev_info':{'capacity':8000}}]}
        if name=='grid':
            return [{'channels':[{'phase':'L1','voltage':240,'current':2,'freq':50,
                                  'activePower':-400,'reactivePower':30},
                                 {'phase':'unknown','voltage':1}]}]
        if name=='inventory':
            return [{'type':'ENCHARGE','devices':[{'communicating':True,'serial_num':'private'},
                                                   {'communicating':False},{'communicating':None}]}]
        if name=='tariff':
            return {'tariff':{'storage_settings':{'mode':'self-consumption'}}}
        if name=='status':
            return {'profile':{'profile_name':'Region A'}}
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
        details=result.pop('gateway_measurements')
        assert details[0]['gateway_id']=='primary'
        assert details[0]['resources']['inventory']==[{'type':'ENCHARGE','devices':[
            {'communicating':True},{'communicating':False},{'communicating':None}]}]
        assert 'private' not in str(details)
        assert 'live' not in details[0]['resources']
        assert result=={'produced_wh':2000,'consumed_wh':3000,'imported_wh':4000,'exported_wh':5000,
                        'stored_wh_estimate':4000,'produced_seven_days_wh':12000,'produced_lifetime_wh':50000,
                        'consumed_seven_days_wh':18000,'consumed_lifetime_wh':60000,
                        'grid_phases':[{'phase':'L1','voltage_v':240,'current_a':2,'frequency_hz':50,
                                        'active_w':-400,'reactive_var':30}],
                        'net_electrical':{'apparent_va':1200,'reactive_var':-100,'power_factor':.9},
                        'battery_profile':'self-consumption','grid_profile':'Region A',
                        'equipment':[{'type':'ENCHARGE','count':3,'communicating':1,'unknown':1}],'errors':[]}


def test_energy_summary_reports_unavailable_resources(settings, monkeypatch):
    async def resource(self,name):
        raise RuntimeError('/test: HTTP 403')
    monkeypatch.setattr(Gateway,'get_resource',resource)
    with TestClient(app) as client:
        assert client.post('/api/gateways',json=gateway()).status_code==201
        result=client.get('/api/energy-summary').json()
        assert result['produced_wh'] is None and result['imported_wh'] is None
        assert any('HTTP 403' in error for error in result['errors'])


def test_energy_summary_does_not_display_invalid_power_factor(settings, monkeypatch):
    async def resource(self,name):
        if name=='consumption':
            return [{'reportType':'net-consumption','cumulative':{'pwrFactor':1.75}}]
        return {}
    monkeypatch.setattr(Gateway,'get_resource',resource)
    with TestClient(app) as client:
        assert client.post('/api/gateways',json=gateway()).status_code==201
        result=client.get('/api/energy-summary').json()
        assert result['net_electrical']['power_factor'] is None
        assert result['gateway_measurements'][0]['resources']['consumption'][0]['cumulative']['pwrFactor']==1.75
