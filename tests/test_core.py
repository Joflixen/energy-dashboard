import pytest

from app.core import normalise,aggregate,estimate_flow_routes

def test_live_units():
    x=normalise({'meters':{'soc':65,'pv':{'agg_p_mw':1200000},'grid':{'agg_p_mw':-200000},
                           'storage':{'agg_p_mw':-300000}}},'a')
    assert x['solar_w']==1200 and x['grid_w']==-200 and x['load_w'] is None and x['battery_soc']==65
    assert x['battery_w']==-300

def test_documented_production_fallbacks():
    assert normalise({'production':{'pcu':{'wattsNow':750}}},'a','energy')['solar_w']==750
    assert normalise({'wattsNow':230},'a','production_v1')['solar_w']==230

def test_no_double_count():
    a=dict(gateway_id='a',solar_w=100,load_w=500,grid_w=50,battery_w=None,battery_soc=None)
    b=dict(gateway_id='b',solar_w=200,load_w=500,grid_w=50,battery_w=None,battery_soc=None)
    v=aggregate([a,b],[{'id':'a','site_meter':True},{'id':'b'}])
    assert v['solar_w']==300 and v['load_w']==500 and v['grid_w']==50 and not v['battery_present']

def test_battery_runtime():
    a=dict(gateway_id='a',solar_w=100,load_w=500,grid_w=50,battery_w=2000,battery_soc=60,battery_capacity_kwh=10)
    v=aggregate([a],[{'id':'a','site_meter':True}],{'reserve_percent':10})
    assert v['battery_runtime_hours']==2.5
    a['battery_w']=-2000
    assert aggregate([a],[{'id':'a','site_meter':True}],{'reserve_percent':10})['battery_runtime_hours'] is None

def test_flow_routes_for_import_and_discharge():
    reading=dict(solar_w=1000,load_w=2600,grid_w=1500,battery_present=True,battery_w=100)
    assert estimate_flow_routes(reading)=={
        'flow_status':'estimated','flow_routes':['solar-home','battery-home','grid-home']}

def test_flow_routes_for_solar_charging_and_export():
    reading=dict(solar_w=5000,load_w=2000,grid_w=-2000,battery_present=True,battery_w=-1000)
    assert estimate_flow_routes(reading)=={
        'flow_status':'estimated','flow_routes':['solar-home','solar-battery','solar-grid']}

def test_solar_surplus_follows_measured_charging_and_export():
    reading=dict(solar_w=3000,load_w=1000,grid_w=0,battery_present=True,battery_w=-2000,battery_soc=50)
    assert estimate_flow_routes(reading)['flow_routes']==['solar-home','solar-battery']
    reading.update(grid_w=-2000,battery_w=0,battery_soc=100)
    assert estimate_flow_routes(reading)['flow_routes']==['solar-home','solar-grid']
    reading['battery_soc']=50
    assert estimate_flow_routes(reading)['flow_routes']==['solar-home','solar-grid']

def test_flow_routes_for_grid_charging_and_battery_export():
    charging=dict(solar_w=0,load_w=300,grid_w=1300,battery_present=True,battery_w=-1000)
    assert estimate_flow_routes(charging)['flow_routes']==['grid-home','grid-battery']
    exporting=dict(solar_w=0,load_w=300,grid_w=-700,battery_present=True,battery_w=1000)
    assert estimate_flow_routes(exporting)['flow_routes']==['battery-home','battery-grid']

def test_flow_routes_require_complete_balanced_readings():
    reading=dict(solar_w=500,load_w=1000,grid_w=500,battery_present=False,battery_w=None)
    assert estimate_flow_routes(reading)['flow_routes']==['solar-home','grid-home']
    assert estimate_flow_routes({**reading,'grid_w':None})['flow_status']=='incomplete'
    assert estimate_flow_routes({**reading,'battery_present':True})['flow_status']=='incomplete'
    assert estimate_flow_routes({**reading,'grid_w':200})=={'flow_status':'unbalanced','flow_routes':[]}
    assert estimate_flow_routes({**reading,'grid_w':480})['flow_status']=='estimated'

@pytest.mark.parametrize('load,grid,status', [
    (1000,450,'estimated'), (1000,449,'unbalanced'),
    (4000,1800,'estimated'), (4000,1799,'unbalanced'),
])
def test_flow_balance_tolerance(load,grid,status):
    reading=dict(solar_w=load/2,load_w=load,grid_w=grid,battery_present=False)
    assert estimate_flow_routes(reading)['flow_status']==status
