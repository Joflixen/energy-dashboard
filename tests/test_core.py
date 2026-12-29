import pytest

from app.core import normalise,aggregate,estimate_flow_routes,normalise_batteries

def test_live_units():
    x=normalise({'meters':{'soc':65,'pv':{'agg_p_mw':1200000},'grid':{'agg_p_mw':-200000},
                           'storage':{'agg_p_mw':-300000}}},'a')
    assert x['solar_w']==1200 and x['grid_w']==-200 and x['load_w'] is None and x['battery_soc']==65
    assert x['battery_w']==-300

@pytest.mark.parametrize('count,expected', [
    (1,{'A':123.456}),
    (2,{'A':123.456,'B':0}),
    (3,{'A':123.456,'B':0,'C':None}),
])
def test_live_phase_loads_use_reported_count_and_milliwatts(count,expected):
    payload={'meters':{'phase_count':count,'load':{
        'agg_p_ph_a_mw':123456,'agg_p_ph_b_mw':0,'agg_p_ph_c_mw':-10}}}
    assert normalise(payload,'a')['phase_load_w']==expected

def test_phase_loads_do_not_infer_missing_count_or_invalid_values():
    assert normalise({'meters':{'load':{'agg_p_ph_a_mw':1000}}},'a')['phase_load_w'] is None
    assert normalise({'meters':{'phase_count':True,'load':{}}},'a')['phase_load_w'] is None
    assert normalise({'meters':{'phase_count':2,'load':{'agg_p_ph_a_mw':float('nan')}}},'a')['phase_load_w']=={'A':None,'B':None}
    assert normalise({'meters':{'phase_count':2}},'a')['phase_load_w']=={'A':None,'B':None}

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

def test_gateway_reserve_overrides_configured_reserve():
    a=normalise({'meters':{'soc':60,'backup_soc':20,'storage':{'agg_p_mw':2000000}}},'a')
    a['battery_capacity_kwh']=10
    v=aggregate([a],[{'id':'a'}],{'reserve_percent':10})
    assert v['battery_reserve_percent']==20 and v['battery_runtime_hours']==2
    a['battery_reserve_percent']=None
    assert aggregate([a],[{'id':'a'}],{'reserve_percent':30})['battery_reserve_percent']==30

def test_battery_inventory_uses_individual_charge_and_led_states():
    devices=[{'serial_num':str(i),'percentFull':soc,'encharge_capacity':5000,'led_status':led,
              'communicating':True,'last_rpt_date':1000}
             for i,(soc,led) in enumerate([(20,12),(30,13),(40,14),(50,15),(60,16),(70,17),(80,9)])]
    result=normalise_batteries([{'type':'ENPOWER','devices':[{}]},{'type':'ENCHARGE','devices':devices}])
    assert [b['state'] for b in result['batteries']]==['charging','discharging','idle','idle','idle','idle','other']
    assert [b['soc'] for b in result['batteries']]==[20,30,40,50,60,70,80]
    assert result['stored_wh_estimate']==17500
    assert all(b['last_reported']==1000 for b in result['batteries'])
    assert 'serial_num' not in result['batteries'][0]

def test_battery_inventory_does_not_invent_missing_readings():
    devices=[{'percentFull':45,'encharge_capacity':5000,'led_status':13,'communicating':False},
             {'percentFull':110,'encharge_capacity':5000,'led_status':None}]
    result=normalise_batteries([{'type':'ENCHARGE','devices':devices}])
    assert [b['soc'] for b in result['batteries']]==[None,None]
    assert [b['state'] for b in result['batteries']]==['other','other']
    assert result['stored_wh_estimate'] is None
    with pytest.raises(ValueError):
        normalise_batteries([{'type':'ENCHARGE','devices':None}])

def test_flow_routes_for_import_and_discharge():
    reading=dict(solar_w=1000,load_w=2600,grid_w=1500,battery_present=True,battery_w=100)
    assert estimate_flow_routes(reading)=={
        'flow_status':'estimated','flow_routes':['solar-home','battery-home','grid-home'],
        'flow_power_w':{'solar-home':1000,'battery-home':100,'grid-home':1500}}

def test_flow_routes_for_solar_charging_and_export():
    reading=dict(solar_w=5000,load_w=2000,grid_w=-2000,battery_present=True,battery_w=-1000)
    assert estimate_flow_routes(reading)=={
        'flow_status':'estimated','flow_routes':['solar-home','solar-battery','solar-grid'],
        'flow_power_w':{'solar-home':2000,'solar-battery':1000,'solar-grid':2000}}

def test_solar_surplus_follows_measured_charging_and_export():
    reading=dict(solar_w=3000,load_w=1000,grid_w=0,battery_present=True,battery_w=-2000,battery_soc=50)
    assert estimate_flow_routes(reading)['flow_routes']==['solar-home','solar-battery']
    reading.update(grid_w=-2000,battery_w=0,battery_soc=100)
    assert estimate_flow_routes(reading)['flow_routes']==['solar-home','solar-grid']
    reading['battery_soc']=50
    assert estimate_flow_routes(reading)['flow_routes']==['solar-home','solar-grid']

def test_flow_routes_for_grid_charging_and_battery_export():
    charging=dict(solar_w=0,load_w=300,grid_w=1300,battery_present=True,battery_w=-1000)
    assert estimate_flow_routes(charging)['flow_power_w']=={'grid-home':300,'grid-battery':1000}
    exporting=dict(solar_w=0,load_w=300,grid_w=-700,battery_present=True,battery_w=1000)
    assert estimate_flow_routes(exporting)['flow_power_w']=={'battery-home':300,'battery-grid':700}

def test_flow_routes_require_complete_balanced_readings():
    reading=dict(solar_w=500,load_w=1000,grid_w=500,battery_present=False,battery_w=None)
    assert estimate_flow_routes(reading)['flow_routes']==['solar-home','grid-home']
    assert estimate_flow_routes({**reading,'grid_w':None})['flow_status']=='incomplete'
    assert estimate_flow_routes({**reading,'battery_present':True})['flow_status']=='incomplete'
    assert estimate_flow_routes({**reading,'grid_w':200})=={'flow_status':'unbalanced','flow_routes':[],'flow_power_w':{}}
    assert estimate_flow_routes({**reading,'grid_w':480})['flow_status']=='estimated'

def test_flow_power_includes_positive_sub_watt_and_excludes_idle_routes():
    reading=dict(solar_w=0.005,load_w=0.005,grid_w=0,battery_present=True,battery_w=0)
    assert estimate_flow_routes(reading)=={
        'flow_status':'estimated','flow_routes':['solar-home'],'flow_power_w':{'solar-home':0.005}}
    reading.update(solar_w=0,load_w=0)
    assert estimate_flow_routes(reading)=={'flow_status':'estimated','flow_routes':[],'flow_power_w':{}}

@pytest.mark.parametrize('load,grid,status', [
    (1000,450,'estimated'), (1000,449,'unbalanced'),
    (4000,1800,'estimated'), (4000,1799,'unbalanced'),
])
def test_flow_balance_tolerance(load,grid,status):
    reading=dict(solar_w=load/2,load_w=load,grid_w=grid,battery_present=False)
    assert estimate_flow_routes(reading)['flow_status']==status
