from collections import Counter
from datetime import datetime,timezone
import asyncio
import math
import xml.etree.ElementTree as ET
import httpx

# Gateway requests sent since startup, reported by /api/health to make load visible.
request_counts=Counter()
# Seconds each on-demand resource is reused before the gateway is asked again.
CACHE_SECONDS={'inventory':60,'energy':300,'consumption':300,'grid':300,'tariff':900,'devices':3600,'status':86400}

def timestamp(): return datetime.now(timezone.utc).isoformat()
def num(v):
    try:
        value=float(v) if v is not None and not isinstance(v,bool) else None
        return value if value is not None and math.isfinite(value) else None
    except (ValueError,TypeError): return None

def nested(obj,*keys):
    for k in keys:
        if not isinstance(obj,dict): return None
        obj=obj.get(k)
    return obj

def phase_loads(meters):
    count=meters.get('phase_count') if isinstance(meters,dict) else None
    load=meters.get('load') if isinstance(meters,dict) else None
    if type(count) is not int or count not in (1,2,3):
        return None
    if not isinstance(load,dict): load={}
    result={}
    for phase in 'abc'[:count]:
        value=num(load.get('agg_p_ph_'+phase+'_mw'))
        result[phase.upper()]=value/1000 if value is not None and value>=0 else None
    return result

def normalise(payload,source,kind='live'):
    if kind=='live':
        meters=payload.get('meters') or {}
        def power(k):
            v=num(nested(meters,k,'agg_p_mw'))
            return v/1000 if v is not None else None
        soc=num(nested(meters,'soc'))
        if soc is None: soc=num(nested(meters,'enc_agg_soc'))
        if soc is None: soc=num(payload.get('soc'))
        if soc is None: soc=num(nested(payload,'battery','soc'))
        if soc is None: soc=num(nested(payload,'storage','soc'))
        if soc is not None and not 0<=soc<=100: soc=None
        reserve=num(nested(meters,'backup_soc'))
        if reserve is not None and not 0<=reserve<=100: reserve=None
        return dict(battery_reserve_percent=reserve,gateway_id=source,timestamp=timestamp(),solar_w=power('pv'),load_w=power('load'),grid_w=power('grid'),battery_w=power('storage'),battery_soc=soc,battery_capacity_kwh=num(nested(payload,'battery','usable_capacity_kwh')),phase_load_w=phase_loads(meters))
    if kind=='energy':
        solar=num(nested(payload,'production','pcu','wattsNow'))
    elif kind=='production_v1':
        solar=num(payload.get('wattsNow'))
    else:
        rows=payload.get('production',[])
        solar=next((num(x.get('wNow')) for x in rows if x.get('type')=='inverters'),None)
        if solar is None: solar=next((num(x.get('wNow')) for x in rows if x.get('type')=='eim'),None)
    return dict(gateway_id=source,timestamp=timestamp(),solar_w=solar,load_w=None,grid_w=None,battery_w=None,battery_soc=None,battery_capacity_kwh=None)

RESOURCES={
    'system':('/info','xml'),
    'devices':('/ivp/ensemble/device_list','json'),
    'meters':('/ivp/meters','json'),
    'readings':('/ivp/meters/readings','json'),
    'production':('/api/v1/production','json'),
    'energy':('/ivp/pdm/energy','json'),
    'inverters':('/api/v1/production/inverters','json'),
    'live':('/ivp/livedata/status','json'),
    'inventory':('/ivp/ensemble/inventory','json'),
    'consumption':('/ivp/meters/reports/consumption','json'),
    'grid':('/ivp/meters/gridReading','json'),
    'production_json':('/production.json','json'),
    'tariff':('/admin/lib/tariff','json'),
    'status':('/ivp/sc/status','json'),
}

def normalise_batteries(inventory):
    if not isinstance(inventory,list):
        raise ValueError('Invalid battery inventory')
    devices=[]
    for group in inventory:
        if not isinstance(group,dict):
            raise ValueError('Invalid battery inventory')
        if group.get('type')=='ENCHARGE':
            rows=group.get('devices')
            if not isinstance(rows,list) or any(not isinstance(row,dict) for row in rows):
                raise ValueError('Invalid battery inventory')
            devices.extend(rows)
    devices.sort(key=lambda device:str(device.get('serial_num') or ''))
    batteries=[]
    stored=[]
    capacities=[]
    for device in devices:
        communicating=device.get('communicating') is not False
        soc=num(device.get('percentFull')) if communicating else None
        if soc is not None and not 0<=soc<=100: soc=None
        capacity=num(device.get('encharge_capacity'))
        led=device.get('led_status')
        status=({12:'charging',13:'discharging',14:'idle',15:'idle',16:'idle',17:'idle'}.get(led,'other')
                if communicating and isinstance(led,int) and not isinstance(led,bool) else 'other')
        reported=num(device.get('last_rpt_date'))
        batteries.append({'soc':soc,'state':status,'last_reported':reported if reported and reported>0 else None})
        stored.append(capacity*(soc/100) if capacity is not None and capacity>0 and soc is not None else None)
        capacities.append(capacity if capacity is not None and capacity>0 else None)
    total=sum(stored) if stored and all(v is not None for v in stored) else None
    return {'batteries':batteries,'stored_wh_estimate':total if total is not None and math.isfinite(total) else None,
            'capacity_wh':sum(capacities) if capacities and all(v is not None for v in capacities) else None}

class Gateway:
    def __init__(self,c):
        if c['type'] not in ('iq_gateway','system_controller','envoy_s'): raise ValueError('Unsupported connector')
        self.config=c
        # One long-lived connection avoids a TLS handshake per request. The generous timeout
        # avoids abandoning requests that a busy gateway would still have to process.
        self.client=httpx.AsyncClient(timeout=15,verify=c.get('verify_tls',True),follow_redirects=False,
                                      limits=httpx.Limits(max_connections=1,keepalive_expiry=120))
        self.lock=asyncio.Lock()
        self.cache={}
        self.source=None
    async def close(self): await self.client.aclose()
    async def cached(self,name,seconds):
        # The lock sends one request at a time and lets concurrent callers share the result.
        async with self.lock:
            loop=asyncio.get_running_loop()
            entry=self.cache.get(name)
            if entry is None or loop.time()>=entry[0]:
                try:
                    value,lifetime=await self.get_resource(name),seconds
                except RuntimeError as e:
                    value,lifetime=e,min(seconds,60)
                entry=self.cache[name]=(loop.time()+lifetime,value)
        if isinstance(entry[1],Exception): raise RuntimeError(str(entry[1]))
        return entry[1]
    async def get_resource(self,name):
        if name not in RESOURCES: raise ValueError('Unsupported gateway resource')
        endpoint,kind=RESOURCES[name]
        host='['+self.config['host']+']' if ':' in self.config['host'] else self.config['host']
        headers={'Accept':'application/xml' if kind=='xml' else 'application/json'}
        if name!='system': headers['Authorization']='Bearer '+self.config['token']
        request_counts[endpoint]+=1
        try:
            response=await self.client.get('https://'+host+endpoint,headers=headers)
            response.raise_for_status()
            if kind=='xml':
                root=ET.fromstring(response.content)
                if root.tag!='envoy_info': raise ValueError('Unexpected system response')
                return {'serial_number':root.findtext('device/sn'), 'part_number':root.findtext('device/pn'),
                        'software':root.findtext('device/software')}
            data=response.json()
            if not isinstance(data,(dict,list)): raise ValueError('Unexpected response')
            return data
        except httpx.HTTPStatusError as e:
            raise RuntimeError(endpoint+': HTTP '+str(e.response.status_code)) from e
        except (httpx.HTTPError,httpx.InvalidURL,ValueError,ET.ParseError) as e:
            raise RuntimeError(endpoint+': '+type(e).__name__) from e
    async def read(self):
        c=self.config
        errors=[]
        # Once an endpoint has worked, only that one is requested.
        sources=[('live','live'),('production_json','production'),('energy','energy'),('production','production_v1')]
        for resource,kind in [self.source] if self.source else sources:
            try:
                async with self.lock:
                    payload=await self.get_resource(resource)
                record=normalise(payload,c['id'],kind)
                if record['solar_w'] is not None or record['load_w'] is not None:
                    self.source=(resource,kind)
                    return record
                errors.append(RESOURCES[resource][0]+': no supported fields')
            except RuntimeError as e:
                errors.append(str(e))
                # An unresponsive gateway is not asked for alternatives.
                if isinstance(e.__cause__,httpx.TransportError): raise RuntimeError('; '.join(errors)) from e
            except (ValueError,TypeError,AttributeError) as e: errors.append(RESOURCES[resource][0]+': '+type(e).__name__)
        self.source=None
        raise RuntimeError('; '.join(errors))

def battery_record(records):
    return next((r for r in records if r['battery_soc'] is not None or r['battery_w'] is not None),None)

def aggregate(records,configs,battery_cfg=None):
    battery_cfg=battery_cfg or {};by_id={r['gateway_id']:r for r in records}
    site=next((by_id[c['id']] for c in configs if c.get('site_meter') and c['id'] in by_id),None)
    # No fallback to other consumption meters: prevent false site totals.
    solar=[r['solar_w'] for r in records if r['solar_w'] is not None]
    b=battery_record(records)
    soc=b['battery_soc'] if b else None;power=b['battery_w'] if b else None
    capacity=(b.get('battery_capacity_kwh') if b else None) or battery_cfg.get('usable_capacity_kwh')
    reserve=b.get('battery_reserve_percent') if b else None
    if reserve is None: reserve=float(battery_cfg.get('reserve_percent',10))
    runtime=None
    if soc is not None and capacity is not None and power is not None and power > 50:
        runtime=max(0,(soc-reserve)/100*float(capacity)/(power/1000))
    result=dict(solar_w=sum(solar) if solar else None,load_w=site['load_w'] if site else None,grid_w=site['grid_w'] if site else None,phase_load_w=site.get('phase_load_w') if site else None,battery_present=b is not None,battery_soc=soc,battery_w=power,battery_runtime_hours=runtime,battery_reserve_percent=reserve if b else None,gateways=records)
    result.update(estimate_flow_routes(result))
    return result

def estimate_flow_routes(reading):
    solar,load,grid=(reading.get(k) for k in ('solar_w','load_w','grid_w'))
    battery=reading.get('battery_w') if reading.get('battery_present') else 0
    if any(v is None or not math.isfinite(v) for v in (solar,load,grid,battery)):
        return {'flow_status':'incomplete','flow_routes':[],'flow_power_w':{}}
    supply={'solar':max(0,solar),'battery':max(0,battery),'grid':max(0,grid)}
    demand={'home':max(0,load),'battery':max(0,-battery),'grid':max(0,-grid)}
    produced,consumed=sum(supply.values()),sum(demand.values())
    if abs(produced-consumed)>max(50,0.05*max(produced,consumed)):
        return {'flow_status':'unbalanced','flow_routes':[],'flow_power_w':{}}
    routes=[];route_power={}
    # Allocate local generation and battery discharge to the home before grid import.
    for source,destination in [('solar','home'),('battery','home'),('grid','home'),
                               ('solar','battery'),('grid','battery'),
                               ('solar','grid'),('battery','grid')]:
        amount=min(supply[source],demand[destination])
        if amount>0:
            route=source+'-'+destination
            routes.append(route);route_power[route]=amount
            supply[source]-=amount
            demand[destination]-=amount
    return {'flow_status':'estimated','flow_routes':routes,'flow_power_w':route_power}
