import asyncio
import ipaddress
import logging
import math
import os
import re
import sqlite3
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.core import Gateway, RESOURCES, aggregate, battery_record, nested, num

log = logging.getLogger(__name__)
state = {'latest': {}, 'errors': {}, 'config': {}, 'gateways': [], 'db': None}
CHART_RANGES = (1, 6, 12, 24, 48, 168)


def validate_config(config):
    if not isinstance(config, dict):
        raise ValueError('Configuration must be a YAML mapping')
    if not isinstance(config.get('site', 'Home'), str):
        raise ValueError('site must be text')
    interval = config.get('poll_seconds', 5)
    if isinstance(interval, bool) or not isinstance(interval, (int, float)) or not math.isfinite(interval) or interval < 2:
        raise ValueError('poll_seconds must be a number of at least 2')
    battery = config.get('battery', {})
    if not isinstance(battery, dict):
        raise ValueError('battery must be a mapping')
    for key in ('usable_capacity_kwh', 'reserve_percent'):
        value = battery.get(key)
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0):
            raise ValueError('Invalid battery ' + key)
    if battery.get('reserve_percent') is None and 'reserve_percent' in battery:
        raise ValueError('Invalid battery reserve_percent')
    if battery.get('reserve_percent', 10) > 100:
        raise ValueError('Invalid battery reserve_percent')
    return {key: config[key] for key in ('site', 'poll_seconds', 'battery') if key in config}


def load_gateways(db):
    rows = db.execute('SELECT id, type, host, token, verify_tls, site_meter FROM gateways ORDER BY id').fetchall()
    return [dict(id=r[0], type=r[1], host=r[2], token=r[3], verify_tls=bool(r[4]), site_meter=bool(r[5])) for r in rows]


def refresh_gateways():
    state['gateways'] = load_gateways(state['db'])
    if state['gateways']:
        state['errors'].pop('setup', None)
    else:
        state['errors']['setup'] = 'Open controller settings using the cog to add a controller.'
    state['revision'] += 1
    state['wake'].set()


async def poll(config, db):
    clients = []
    revision = -1
    try:
        while True:
            if revision != state['revision']:
                for client in clients:
                    await client.close()
                clients = [Gateway(c) for c in state['gateways']]
                revision = state['revision']
            state['wake'].clear()
            for gateway in clients:
                try:
                    record = await gateway.read()
                    if revision != state['revision']:
                        break
                    state['latest'][gateway.config['id']] = record
                    state['errors'].pop(gateway.config['id'], None)
                    if db is not None:
                        try:
                            db.execute('INSERT INTO samples VALUES (?,?,?,?,?,?,?)',
                                       (record['gateway_id'], record['timestamp'], record['solar_w'], record['load_w'],
                                        record['grid_w'], record['battery_w'], record['battery_soc']))
                            db.commit()
                            state['errors'].pop('database', None)
                        except sqlite3.Error:
                            state['errors']['database'] = 'Unable to save samples to the database'
                            log.exception('Unable to save samples')
                except (RuntimeError, ValueError, TypeError, KeyError) as error:
                    if revision != state['revision']:
                        break
                    state['latest'].pop(gateway.config['id'], None)
                    state['errors'][gateway.config['id']] = str(error)
                    log.warning('Gateway %s: %s', gateway.config['id'], error)
            if revision != state['revision']:
                continue
            try:
                await asyncio.wait_for(state['wake'].wait(), timeout=config.get('poll_seconds', 5))
            except asyncio.TimeoutError:
                pass
    finally:
        for client in clients:
            await client.close()


@asynccontextmanager
async def lifespan(app):
    state.update(latest={}, errors={}, config={}, gateways=[], db=None, revision=0, wake=asyncio.Event(), chart_range_hours=24)
    config = {}
    config_path = os.getenv('CONFIG_PATH')
    if config_path:
        try:
            config = validate_config(yaml.safe_load(Path(config_path).read_text()))
        except (OSError, UnicodeError, yaml.YAMLError):
            state['errors']['configuration'] = 'Unable to read or parse the configuration file'
            log.error('Unable to read or parse the configuration file')
        except ValueError as error:
            state['errors']['configuration'] = str(error)
            log.error('Invalid configuration: %s', error)
    state['config'] = config
    db = None
    try:
        db_path = os.getenv('DB_PATH', 'energy.db')
        if db_path != ':memory:' and os.name != 'nt':
            try:
                fd = os.open(db_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                pass
            else:
                os.close(fd)
        db = sqlite3.connect(db_path, check_same_thread=False)
        if db_path != ':memory:' and os.name != 'nt':
            os.chmod(db_path, 0o600)
        db.execute('CREATE TABLE IF NOT EXISTS samples(gateway_id TEXT,timestamp TEXT,solar_w REAL,load_w REAL,grid_w REAL,battery_w REAL,battery_soc REAL)')
        db.execute('CREATE TABLE IF NOT EXISTS gateways(id TEXT PRIMARY KEY, type TEXT NOT NULL, host TEXT NOT NULL, token TEXT NOT NULL, verify_tls INTEGER NOT NULL, site_meter INTEGER NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL)')
        db.execute('CREATE INDEX IF NOT EXISTS samples_timestamp ON samples(timestamp)')
        saved = db.execute("SELECT value FROM settings WHERE key='chart_range_hours'").fetchone()
        if saved:
            try:
                hours = int(saved[0])
                if hours not in CHART_RANGES: raise ValueError()
                state['chart_range_hours'] = hours
            except (TypeError, ValueError):
                state['errors']['settings'] = 'Invalid saved chart range; using 24 hours'
        db.commit()
        state['db'] = db
        refresh_gateways()
    except (OSError, sqlite3.Error):
        if db is not None:
            db.close()
        db = None
        state['db'] = None
        state['errors']['database'] = 'Unable to open the application database'
        log.exception('Unable to open the application database')
    task = asyncio.create_task(poll(config, db))
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        if db is not None:
            db.close()
        state['db'] = None


app = FastAPI(lifespan=lifespan)
static = Path(__file__).parent / 'static'
app.mount('/static', StaticFiles(directory=str(static)), name='static')


@app.middleware('http')
async def revalidate_assets(request: Request, call_next):
    response = await call_next(request)
    if request.url.path == '/' or request.url.path.startswith('/static/'):
        response.headers['Cache-Control'] = 'no-cache'
    return response


@app.get('/')
def index():
    return FileResponse(static / 'index.html')


@app.get('/api/health')
def health():
    return {'status': 'ok', 'connected': len(state['latest']), 'errors': state['errors']}


@app.get('/api/live')
def live():
    config = state['config']
    return dict(aggregate(list(state['latest'].values()), state['gateways'], config.get('battery')),
                site=config.get('site', 'Home'), errors=state['errors'])


@app.get('/api/history')
def history(limit: int = 5000, hours: int = None):
    if state['db'] is None:
        raise HTTPException(status_code=503, detail='Sample database unavailable')
    if hours is not None and not 1 <= hours <= 168:
        raise HTTPException(status_code=400, detail='hours must be between 1 and 168')
    try:
        if hours is None:
            rows = state['db'].execute('SELECT gateway_id,timestamp,solar_w,load_w,grid_w,battery_w,battery_soc FROM samples ORDER BY timestamp DESC LIMIT ?',
                                       (min(max(limit, 1), 5000),)).fetchall()
        else:
            now = datetime.now(timezone.utc)
            start = (now - timedelta(hours=hours)).isoformat()
            recent = (now - timedelta(minutes=5)).isoformat()
            rows = state['db'].execute('''
                WITH selected AS (
                    SELECT s.*, CASE WHEN s.timestamp >= ? THEN 30 ELSE 300 END AS interval_seconds
                    FROM samples s JOIN gateways g ON g.id=s.gateway_id
                    WHERE s.timestamp >= ? AND s.timestamp <= ?
                )
                SELECT gateway_id, CAST(strftime('%s', timestamp) AS INTEGER) / interval_seconds * interval_seconds AS bucket,
                       AVG(solar_w), AVG(load_w), AVG(grid_w), AVG(battery_w), AVG(battery_soc), interval_seconds
                FROM selected GROUP BY gateway_id, bucket, interval_seconds ORDER BY bucket, gateway_id
            ''', (recent, start, now.isoformat())).fetchall()
    except sqlite3.Error:
        log.exception('Unable to read sample history')
        raise HTTPException(status_code=503, detail='Sample history unavailable')
    keys = ['gateway_id', 'timestamp', 'solar_w', 'load_w', 'grid_w', 'battery_w', 'battery_soc']
    if hours is not None:
        samples = [dict(zip(keys + ['interval_seconds'], (row[0], datetime.fromtimestamp(row[1], timezone.utc).isoformat(), *row[2:]))) for row in rows]
        battery = battery_record(state['latest'].values())
        sources = {sample['gateway_id'] for sample in samples if sample['battery_soc'] is not None}
        battery_source = battery['gateway_id'] if battery else next(iter(sources)) if len(sources) == 1 else None
        return {'samples': samples, 'solar_sources': [g['id'] for g in state['gateways']],
                'site_meter': next((g['id'] for g in state['gateways'] if g['site_meter']), None),
                'battery_source': battery_source}
    return {'samples': [dict(zip(keys, row)) for row in reversed(rows)]}


@app.get('/api/settings')
async def settings():
    if state['db'] is None:
        raise HTTPException(status_code=503, detail='Application database unavailable')
    return {'chart_range_hours': state['chart_range_hours']}


@app.put('/api/settings')
async def save_settings(request: Request):
    if state['db'] is None:
        raise HTTPException(status_code=503, detail='Application database unavailable')
    if request.headers.get('content-type', '').split(';')[0].strip().lower() != 'application/json':
        raise HTTPException(status_code=415, detail='Expected JSON')
    try:
        data = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail='Invalid JSON')
    hours = data.get('chart_range_hours') if isinstance(data, dict) else None
    if type(hours) is not int or hours not in CHART_RANGES:
        raise HTTPException(status_code=400, detail='Choose a supported chart range')
    try:
        with state['db']:
            state['db'].execute("INSERT OR REPLACE INTO settings(key,value) VALUES ('chart_range_hours',?)", (str(hours),))
    except sqlite3.Error:
        log.error('Unable to save chart settings')
        raise HTTPException(status_code=503, detail='Unable to save chart settings')
    state['chart_range_hours'] = hours
    state['errors'].pop('settings', None)
    return {'chart_range_hours': hours}


def public_gateway(gateway):
    return {key: gateway[key] for key in ('id', 'type', 'host', 'verify_tls', 'site_meter')}


@app.get('/api/gateways')
async def gateways():
    if state['db'] is None:
        raise HTTPException(status_code=503, detail='Application database unavailable')
    return {'gateways': [public_gateway(gateway) for gateway in state['gateways']]}


@app.get('/api/gateways/{gateway_id}/data/{resource}')
async def gateway_data(gateway_id: str, resource: str):
    if resource not in RESOURCES or resource == 'production_json':
        raise HTTPException(status_code=404, detail='Unknown gateway resource')
    config = next((g for g in state['gateways'] if g['id'] == gateway_id), None)
    if config is None:
        raise HTTPException(status_code=404, detail='Gateway not found')
    gateway = Gateway(config)
    try:
        return {'gateway_id': gateway_id, 'resource': resource, 'data': await gateway.get_resource(resource)}
    except RuntimeError as error:
        raise HTTPException(status_code=502, detail=str(error))
    finally:
        await gateway.close()


def nonnegative(value):
    value = num(value)
    return value if value is not None and value >= 0 else None


@app.get('/api/energy-summary')
async def energy_summary():
    if state['db'] is None:
        raise HTTPException(status_code=503, detail='Application database unavailable')
    revision = state['revision']
    configs = list(state['gateways'])
    site = next((g for g in configs if g['site_meter']), None)
    errors = []

    async def collect(config):
        gateway = Gateway(config)
        names = ['energy'] + (['consumption', 'devices'] if config['site_meter'] else [])
        try:
            results = await asyncio.gather(*(gateway.get_resource(name) for name in names), return_exceptions=True)
            data = {}
            for name, result in zip(names, results):
                if isinstance(result, Exception):
                    errors.append(config['id'] + ': ' + (str(result) if isinstance(result, RuntimeError) else name + ' unavailable'))
                else:
                    data[name] = result
            return config['id'], data
        finally:
            await gateway.close()

    records = dict(await asyncio.gather(*(collect(config) for config in configs)))
    if revision != state['revision']:
        raise HTTPException(status_code=409, detail='Gateway settings changed; retry')
    produced = []
    for config in configs:
        data = records[config['id']].get('energy')
        value = nonnegative(nested(data, 'production', 'pcu', 'wattHoursToday'))
        if value is None:
            value = nonnegative(nested(data, 'production', 'eim', 'wattHoursToday'))
        if value is not None:
            produced.append(value)
        else:
            errors.append(config['id'] + ': produced energy unavailable')
    result = {'produced_wh': sum(produced) if configs and len(produced) == len(configs) else None,
              'consumed_wh': None, 'imported_wh': None, 'exported_wh': None, 'stored_wh_estimate': None}
    if site:
        data = records[site['id']]
        result['consumed_wh'] = nonnegative(nested(data.get('energy'), 'consumption', 'eim', 'wattHoursToday'))
        if result['consumed_wh'] is None:
            errors.append(site['id'] + ': consumed energy unavailable')
        reports = data.get('consumption')
        if isinstance(reports, dict):
            reports = [reports]
        net = next((r for r in reports if isinstance(r, dict) and r.get('reportType') == 'net-consumption'), None) if isinstance(reports, list) else None
        result['imported_wh'] = nonnegative(nested(net, 'cumulative', 'whDlvdCum'))
        result['exported_wh'] = nonnegative(nested(net, 'cumulative', 'whRcvdCum'))
        if result['imported_wh'] is None or result['exported_wh'] is None:
            errors.append(site['id'] + ': grid energy counters unavailable')
        devices = data.get('devices')
        devices = devices.get('devices') if isinstance(devices, dict) else None
        batteries = [d for d in devices if isinstance(d, dict) and d.get('device_type') == 13] if isinstance(devices, list) else []
        if batteries:
            capacities = [nonnegative(nested(d, 'dev_info', 'capacity')) for d in batteries]
            soc = state['latest'].get(site['id'], {}).get('battery_soc')
            if all(value is not None and value > 0 for value in capacities) and soc is not None and 0 <= soc <= 100:
                result['stored_wh_estimate'] = sum(capacities) * soc / 100
            else:
                errors.append(site['id'] + ': stored energy estimate unavailable')
    elif configs:
        errors.append('Select a site meter to show consumption and grid totals')
    else:
        errors.append('Add a controller to show energy totals')
    result['errors'] = errors
    return result


async def gateway_input(request, gateway_id=None):
    if request.headers.get('content-type', '').split(';')[0].strip().lower() != 'application/json':
        raise HTTPException(status_code=415, detail='Expected JSON')
    try:
        data = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail='Invalid JSON')
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail='Expected a gateway object')
    identifier = gateway_id if gateway_id is not None else data.get('id')
    if not isinstance(identifier, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', identifier) or identifier in ('setup', 'database', 'configuration', 'settings'):
        raise HTTPException(status_code=400, detail='ID must contain only letters, numbers, underscores or hyphens and be 1-64 characters')
    kind = data.get('type', 'iq_gateway')
    if kind not in ('iq_gateway', 'system_controller', 'envoy_s'):
        raise HTTPException(status_code=400, detail='Unsupported gateway type')
    host = data.get('host')
    try:
        if not isinstance(host, str) or '%' in host:
            raise ValueError()
        host = str(ipaddress.ip_address(host.strip()))
    except ValueError:
        raise HTTPException(status_code=400, detail='Enter a valid controller IP address')
    token = data.get('token', '')
    if not isinstance(token, str):
        raise HTTPException(status_code=400, detail='Invalid API key')
    token = token.strip()
    if (not token and gateway_id is None) or len(token) > 8192 or any(ord(char) < 33 or ord(char) > 126 for char in token):
        raise HTTPException(status_code=400, detail='Enter a valid API key without spaces')
    verify_tls, site_meter = data.get('verify_tls', False), data.get('site_meter', False)
    if not isinstance(verify_tls, bool) or not isinstance(site_meter, bool):
        raise HTTPException(status_code=400, detail='TLS and site meter settings must be true or false')
    return dict(id=identifier, type=kind, host=host, token=token, verify_tls=verify_tls, site_meter=site_meter)


@app.post('/api/gateways', status_code=201)
@app.put('/api/gateways/{gateway_id}')
async def save_gateway(request: Request, gateway_id: str = None):
    db = state['db']
    if db is None:
        raise HTTPException(status_code=503, detail='Application database unavailable')
    gateway = await gateway_input(request, gateway_id)
    existing = next((g for g in state['gateways'] if g['id'] == gateway['id']), None)
    if gateway_id is None and existing:
        raise HTTPException(status_code=409, detail='Gateway ID already exists')
    if gateway_id is not None and not existing:
        raise HTTPException(status_code=404, detail='Gateway not found')
    if existing and not gateway['token']:
        gateway['token'] = existing['token']
    try:
        with db:
            if gateway['site_meter']:
                db.execute('UPDATE gateways SET site_meter=0')
            db.execute('INSERT OR REPLACE INTO gateways(id,type,host,token,verify_tls,site_meter) VALUES (?,?,?,?,?,?)',
                       (gateway['id'], gateway['type'], gateway['host'], gateway['token'], gateway['verify_tls'], gateway['site_meter']))
        state['latest'].pop(gateway['id'], None)
        state['errors'].pop(gateway['id'], None)
        refresh_gateways()
    except sqlite3.Error:
        log.error('Unable to save gateway settings')
        raise HTTPException(status_code=503, detail='Unable to save gateway settings')
    return public_gateway(gateway)


@app.delete('/api/gateways/{gateway_id}', status_code=204)
async def delete_gateway(gateway_id: str):
    db = state['db']
    if db is None:
        raise HTTPException(status_code=503, detail='Application database unavailable')
    try:
        with db:
            cursor = db.execute('DELETE FROM gateways WHERE id=?', (gateway_id,))
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail='Gateway not found')
        state['latest'].pop(gateway_id, None)
        state['errors'].pop(gateway_id, None)
        refresh_gateways()
    except sqlite3.Error:
        log.error('Unable to delete gateway settings')
        raise HTTPException(status_code=503, detail='Unable to delete gateway settings')
