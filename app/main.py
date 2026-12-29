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
from zoneinfo import ZoneInfo

import yaml
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app import tariff as tariffs
from app.core import (CACHE_SECONDS, Gateway, RESOURCES, aggregate, battery_record, nested, normalise_batteries,
                      num, request_counts)

log = logging.getLogger(__name__)
state = {'latest': {}, 'errors': {}, 'config': {}, 'gateways': [], 'db': None}
CHART_RANGES = (1, 6, 12, 24, 48, 168)
CHART_CYCLE_MAX_SECONDS = 3600
PHASE_INCREMENTS_KW = (0.2, 0.5, 1)
POLL_SECONDS = 10
# Kept under the 30-second history bucket so recorded history has no holes.
IDLE_POLL_SECONDS = 25
VIEWER_TIMEOUT_SECONDS = 30
MAX_BACKOFF_SECONDS = 120
LEGACY_PHASE_INCREMENT_MAX_KW = 1000
SETTINGS_KEYS = ('chart_range_hours', 'chart_auto_cycle', 'chart_cycle_seconds', 'chart_smoothing', 'phase_increment_kw')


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


def connection_key(config):
    return tuple(config[key] for key in ('id', 'type', 'host', 'token', 'verify_tls'))


def connection(config):
    """The shared client for a gateway, so every caller uses one connection and cache."""
    key = connection_key(config)
    if key not in state['connections']:
        state['connections'][key] = Gateway(config)
    return state['connections'][key]


def poll_delay(config):
    """Seconds until the next live reading: slower when no dashboard is watching."""
    interval = config.get('poll_seconds', POLL_SECONDS)
    watched = asyncio.get_running_loop().time() - state['viewed'] < VIEWER_TIMEOUT_SECONDS
    return interval if watched else max(interval, IDLE_POLL_SECONDS)


async def poll(config, db):
    revision = -1
    failures, retry_at = {}, {}
    loop = asyncio.get_running_loop()
    try:
        while True:
            if revision != state['revision']:
                current = {connection_key(c) for c in state['gateways']}
                for key in [key for key in state['connections'] if key not in current]:
                    await state['connections'].pop(key).close()
                failures, retry_at = {}, {}
                revision = state['revision']
            state['wake'].clear()
            for gateway in [connection(c) for c in state['gateways']]:
                if loop.time() < retry_at.get(gateway.config['id'], 0):
                    continue
                try:
                    record = await gateway.read()
                    failures.pop(gateway.config['id'], None)
                    if revision != state['revision']:
                        break
                    state['latest'][gateway.config['id']] = record
                    state['errors'].pop(gateway.config['id'], None)
                    if db is not None:
                        try:
                            db.execute('INSERT INTO samples VALUES (?,?,?,?,?,?,?)',
                                       (record['gateway_id'], record['timestamp'], record['solar_w'], record['load_w'],
                                        record['grid_w'], record['battery_w'], record['battery_soc']))
                            phases = record.get('phase_load_w')
                            if gateway.config['site_meter'] and phases is not None:
                                db.execute('INSERT INTO phase_samples VALUES (?,?,?,?,?)',
                                           (record['gateway_id'], record['timestamp'],
                                            phases.get('A'), phases.get('B'), phases.get('C')))
                            db.commit()
                            state['errors'].pop('database', None)
                        except sqlite3.Error:
                            db.rollback()
                            state['errors']['database'] = 'Unable to save samples to the database'
                            log.exception('Unable to save samples')
                except (RuntimeError, ValueError, TypeError, KeyError) as error:
                    if revision != state['revision']:
                        break
                    state['latest'].pop(gateway.config['id'], None)
                    state['errors'][gateway.config['id']] = str(error)
                    log.warning('Gateway %s: %s', gateway.config['id'], error)
                    # Back off so a struggling gateway gets room to recover.
                    count = failures[gateway.config['id']] = min(failures.get(gateway.config['id'], 0) + 1, 6)
                    delay = min(config.get('poll_seconds', POLL_SECONDS) * 2 ** count, MAX_BACKOFF_SECONDS)
                    retry_at[gateway.config['id']] = loop.time() + delay
            if revision != state['revision']:
                continue
            try:
                await asyncio.wait_for(state['wake'].wait(), timeout=poll_delay(config))
            except asyncio.TimeoutError:
                pass
    finally:
        for client in state['connections'].values():
            await client.close()


@asynccontextmanager
async def lifespan(app):
    state.update(latest={}, errors={}, config={}, gateways=[], db=None, revision=0, wake=asyncio.Event(),
                 chart_range_hours=24, chart_auto_cycle=False, chart_cycle_seconds=10, chart_smoothing=False,
                 phase_increment_kw=1, connections={}, viewed=float('-inf'))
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
        db.execute('CREATE TABLE IF NOT EXISTS phase_samples(gateway_id TEXT,timestamp TEXT,phase_a_w REAL,phase_b_w REAL,phase_c_w REAL)')
        db.execute('CREATE TABLE IF NOT EXISTS gateways(id TEXT PRIMARY KEY, type TEXT NOT NULL, host TEXT NOT NULL, token TEXT NOT NULL, verify_tls INTEGER NOT NULL, site_meter INTEGER NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL)')
        db.execute('CREATE INDEX IF NOT EXISTS samples_timestamp ON samples(timestamp)')
        db.execute('CREATE INDEX IF NOT EXISTS phase_samples_gateway_timestamp ON phase_samples(gateway_id,timestamp)')
        saved = db.execute("SELECT value FROM settings WHERE key='chart_range_hours'").fetchone()
        if saved:
            try:
                hours = int(saved[0])
                if hours not in CHART_RANGES: raise ValueError()
                state['chart_range_hours'] = hours
            except (TypeError, ValueError):
                state['errors']['settings'] = 'Invalid saved chart range; using 24 hours'
        saved_cycle = db.execute("SELECT key,value FROM settings WHERE key IN ('chart_auto_cycle','chart_cycle_seconds','chart_smoothing')").fetchall()
        for key, value in saved_cycle:
            if key in ('chart_auto_cycle', 'chart_smoothing') and value in ('true', 'false'):
                state[key] = value == 'true'
            elif key == 'chart_cycle_seconds' and value.isdigit() and 1 <= int(value) <= CHART_CYCLE_MAX_SECONDS:
                state[key] = int(value)
            else:
                state['errors']['settings'] = 'Invalid saved chart settings; using defaults for invalid values'
        saved_phase = db.execute("SELECT value FROM settings WHERE key='phase_increment_kw'").fetchone()
        if saved_phase:
            value = saved_phase[0]
            saved_increment = next((kw for kw in PHASE_INCREMENTS_KW if value == str(kw)), None)
            if saved_increment is not None:
                state['phase_increment_kw'] = saved_increment
            # Whole-kW values saved by earlier versions fall back to the largest supported step.
            elif not (value.isdigit() and 1 <= int(value) <= LEGACY_PHASE_INCREMENT_MAX_KW):
                state['errors']['settings'] = 'Invalid saved phase rounding; using 1 kW'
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
    return {'status': 'ok', 'connected': len(state['latest']), 'errors': state['errors'],
            'gateway_requests': dict(request_counts)}


@app.get('/api/live')
async def live():
    now = asyncio.get_running_loop().time()
    if now - state['viewed'] >= VIEWER_TIMEOUT_SECONDS:
        state['wake'].set()
    state['viewed'] = now
    config = state['config']
    result = aggregate(list(state['latest'].values()), state['gateways'], config.get('battery'))
    phases = result['phase_load_w']
    result['phase_scale_w'] = None
    result['phase_peak_w'] = None
    site = next((g['id'] for g in state['gateways'] if g['site_meter']), None)
    if phases is not None and site and state['db'] is not None:
        now = datetime.now(timezone.utc)
        try:
            row = state['db'].execute('''SELECT MAX(phase_a_w), MAX(phase_b_w), MAX(phase_c_w)
                FROM phase_samples WHERE gateway_id=? AND timestamp>=? AND timestamp<=?''',
                (site, (now-timedelta(hours=24)).isoformat(), now.isoformat())).fetchone()
            peaks = {}
            for phase, historical in zip('ABC', row):
                if phase in phases:
                    candidates = [v for v in (historical, phases[phase]) if v is not None]
                    peaks[phase] = max(candidates) if candidates else None
            result['phase_peak_w'] = peaks
            averages = state['db'].execute('''SELECT AVG(phase_a_w), AVG(phase_b_w), AVG(phase_c_w)
                FROM phase_samples WHERE gateway_id=? AND timestamp>=? AND timestamp<=?''',
                (site, (now-timedelta(minutes=5)).isoformat(), now.isoformat())).fetchone()
            values = [average if average is not None else phases[phase]
                      for phase, average in zip('ABC', averages) if phase in phases]
            values = [value for value in values if value is not None]
            if values:
                increment = round(state['phase_increment_kw'] * 1000)
                result['phase_scale_w'] = max(1, math.ceil(max(values)/increment))*increment
            state['errors'].pop('phase_history', None)
        except sqlite3.Error:
            state['errors']['phase_history'] = 'Phase load history unavailable'
            log.exception('Unable to read phase load history')
    return dict(result, site=config.get('site', 'Home'), errors=state['errors'])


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
    return {key: state[key] for key in SETTINGS_KEYS}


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
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail='Expected a JSON object')
    hours = data.get('chart_range_hours', state['chart_range_hours'])
    if type(hours) is not int or hours not in CHART_RANGES:
        raise HTTPException(status_code=400, detail='Choose a supported chart range')
    smoothing = data.get('chart_smoothing', state['chart_smoothing'])
    if type(smoothing) is not bool:
        raise HTTPException(status_code=400, detail='Chart smoothing must be true or false')
    enabled = data.get('chart_auto_cycle', state['chart_auto_cycle'])
    seconds = data.get('chart_cycle_seconds', state['chart_cycle_seconds'])
    increment = data.get('phase_increment_kw', state['phase_increment_kw'])
    if type(enabled) is not bool:
        raise HTTPException(status_code=400, detail='Chart auto-cycle must be true or false')
    if type(seconds) is not int or not 1 <= seconds <= CHART_CYCLE_MAX_SECONDS:
        raise HTTPException(status_code=400, detail='Chart cycle interval must be between 1 and 3600 seconds')
    if type(increment) not in (int, float) or increment not in PHASE_INCREMENTS_KW:
        raise HTTPException(status_code=400, detail='Phase rounding must be 0.2, 0.5 or 1 kW')
    increment = PHASE_INCREMENTS_KW[PHASE_INCREMENTS_KW.index(increment)]
    try:
        with state['db']:
            state['db'].executemany('INSERT OR REPLACE INTO settings(key,value) VALUES (?,?)', [
                ('chart_range_hours', str(hours)), ('chart_auto_cycle', str(enabled).lower()),
                ('chart_cycle_seconds', str(seconds)), ('chart_smoothing', str(smoothing).lower()),
                ('phase_increment_kw', str(increment))])
    except sqlite3.Error:
        log.error('Unable to save chart settings')
        raise HTTPException(status_code=503, detail='Unable to save chart settings')
    state['chart_range_hours'] = hours
    state['chart_auto_cycle'] = enabled
    state['chart_cycle_seconds'] = seconds
    state['chart_smoothing'] = smoothing
    state['phase_increment_kw'] = increment
    state['errors'].pop('settings', None)
    return {key: state[key] for key in SETTINGS_KEYS}


def public_gateway(gateway):
    return {key: gateway[key] for key in ('id', 'type', 'host', 'verify_tls', 'site_meter')}


@app.get('/api/gateways')
async def gateways():
    if state['db'] is None:
        raise HTTPException(status_code=503, detail='Application database unavailable')
    return {'gateways': [public_gateway(gateway) for gateway in state['gateways']]}


@app.get('/api/gateways/{gateway_id}/token')
async def gateway_token(gateway_id: str):
    if state['db'] is None:
        raise HTTPException(status_code=503, detail='Application database unavailable')
    gateway = next((g for g in state['gateways'] if g['id'] == gateway_id), None)
    if gateway is None:
        raise HTTPException(status_code=404, detail='Gateway not found')
    return JSONResponse({'token': gateway['token']}, headers={'Cache-Control': 'no-store'})


@app.get('/api/gateways/{gateway_id}/data/{resource}')
async def gateway_data(gateway_id: str, resource: str):
    if resource not in RESOURCES or resource == 'production_json':
        raise HTTPException(status_code=404, detail='Unknown gateway resource')
    config = next((g for g in state['gateways'] if g['id'] == gateway_id), None)
    if config is None:
        raise HTTPException(status_code=404, detail='Gateway not found')
    try:
        data = await connection(config).cached(resource, CACHE_SECONDS.get(resource, 10))
        return {'gateway_id': gateway_id, 'resource': resource, 'data': data}
    except RuntimeError as error:
        raise HTTPException(status_code=502, detail=str(error))

@app.get('/api/batteries')
async def batteries():
    revision = state['revision']
    record = battery_record(state['latest'].values())
    config = next((g for g in state['gateways'] if record and g['id'] == record['gateway_id']), None)
    if config is None:
        raise HTTPException(status_code=503, detail='Battery gateway unavailable')
    try:
        result = normalise_batteries(await connection(config).cached('inventory', CACHE_SECONDS['inventory']))
        if revision != state['revision']:
            raise HTTPException(status_code=409, detail='Gateway settings changed; retry')
        return dict(result, gateway_id=config['id'])
    except RuntimeError as error:
        raise HTTPException(status_code=502, detail=str(error))
    except ValueError:
        log.warning('Invalid battery inventory from gateway %s', config['id'])
        raise HTTPException(status_code=502, detail='Invalid battery inventory')


def nonnegative(value):
    value = num(value)
    return value if value is not None and value >= 0 else None


MEASUREMENT_CONTAINERS = {
    'production', 'consumption', 'pcu', 'rgm', 'eim', 'connection', 'meters', 'pv', 'storage',
    'grid', 'load', 'generator', 'IQPM status', 'cumulative', 'lines', 'channels', 'devices',
}
MEASUREMENT_FIELDS = {
    'type', 'device_type', 'status', 'fsm_state', 'commission_state', 'com_interface_str', 'communicating',
    'admin_state_str', 'device_status', 'state', 'measurementType', 'phaseMode', 'phaseCount',
    'meteringStatus', 'statusFlags', 'reportType', 'phase', 'software', 'part_number',
    'mqtt_state', 'prov_state', 'auth_state', 'sc_stream', 'sc_debug',
    'wattHoursToday', 'wattHoursSevenDays', 'wattHoursLifetime', 'wattsNow', 'lastReportWatts', 'maxReportWatts',
    'last_update', 'soc', 'main_relay_state', 'gen_relay_state', 'backup_bat_mode', 'backup_soc',
    'is_split_phase', 'phase_count', 'enc_agg_soc', 'enc_agg_energy', 'acb_agg_soc', 'acb_agg_energy',
    'agg_p_mw', 'agg_s_mva', 'agg_p_ph_a_mw', 'agg_p_ph_b_mw', 'agg_p_ph_c_mw',
    'agg_s_ph_a_mva', 'agg_s_ph_b_mva', 'agg_s_ph_c_mva', 'issupported', 'total_PCU_count', 'running_PCU_count',
    'currW', 'actPower', 'apprntPwr', 'reactPwr', 'whDlvdCum', 'whRcvdCum', 'varhLagCum', 'varhLeadCum',
    'vahCum', 'rmsVoltage', 'rmsCurrent', 'pwrFactor', 'freqHz', 'activePower', 'reactivePower',
    'apparentPower', 'voltage', 'current', 'freq', 'actEnergyDlvd', 'actEnergyRcvd', 'apparentEnergy',
    'reactEnergyLagg', 'reactEnergyLead', 'instantaneousDemand', 'percentFull', 'temperature', 'maxCellTemp',
    'reported_enc_grid_state', 'comm_level_sub_ghz', 'comm_level_2_4_ghz', 'led_status', 'dc_switch_off',
    'encharge_capacity', 'sleep_enabled',
}


def public_measurements(value):
    if isinstance(value, list):
        return [public_measurements(item) for item in value]
    if isinstance(value, dict):
        return {key: public_measurements(item) for key, item in value.items()
                if key in MEASUREMENT_CONTAINERS or key in MEASUREMENT_FIELDS}
    if value is None or isinstance(value, (str, bool)):
        return value
    return value if isinstance(value, (int, float)) and math.isfinite(value) else None


@app.get('/api/energy-summary')
async def energy_summary():
    if state['db'] is None:
        raise HTTPException(status_code=503, detail='Application database unavailable')
    revision = state['revision']
    configs = list(state['gateways'])
    site = next((g for g in configs if g['site_meter']), None)
    errors = []

    async def collect(config):
        gateway = connection(config)
        # Only what the dashboard displays is requested.
        names = ['energy']
        if config['site_meter']:
            names += ['consumption', 'devices', 'grid', 'inventory', 'tariff', 'status']
        results = await asyncio.gather(*(gateway.cached(name, CACHE_SECONDS[name]) for name in names),
                                       return_exceptions=True)
        data, unavailable = {}, {}
        for name, result in zip(names, results):
            if isinstance(result, Exception):
                message = str(result) if isinstance(result, RuntimeError) else name + ' unavailable'
                unavailable[name] = message
                if name in ('energy', 'consumption', 'devices', 'grid', 'inventory'):
                    errors.append(config['id'] + ': ' + message)
            else:
                data[name] = result
        return config['id'], (data, unavailable)

    collected = dict(await asyncio.gather(*(collect(config) for config in configs)))
    records = {key: data for key, (data, _) in collected.items()}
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
              'consumed_wh': None, 'imported_wh': None, 'exported_wh': None, 'stored_wh_estimate': None,
              'produced_seven_days_wh': None, 'produced_lifetime_wh': None,
              'consumed_seven_days_wh': None, 'consumed_lifetime_wh': None,
              'grid_phases': None, 'equipment': None, 'net_electrical': None,
              'battery_profile': None, 'grid_profile': None}
    result['gateway_measurements'] = [
        {'gateway_id': config['id'],
         # Tariff and status hold settings rather than measurements.
         'resources': {name: public_measurements(value) for name, value in collected[config['id']][0].items()
                       if name not in ('tariff', 'status')},
         'unavailable': collected[config['id']][1]}
        for config in configs]
    for period, field in [('seven_days', 'wattHoursSevenDays'), ('lifetime', 'wattHoursLifetime')]:
        values = []
        for config in configs:
            data = records[config['id']].get('energy')
            value = nonnegative(nested(data, 'production', 'pcu', field))
            if value is None:
                value = nonnegative(nested(data, 'production', 'eim', field))
            if value is not None:
                values.append(value)
        if configs and len(values) == len(configs):
            result['produced_' + period + '_wh'] = sum(values)
    if site:
        data = records[site['id']]
        for key, path in [('battery_profile', ('tariff', 'tariff', 'storage_settings', 'mode')),
                          ('grid_profile', ('status', 'profile', 'profile_name'))]:
            value = nested(data, *path)
            result[key] = value if isinstance(value, str) and value else None
        result['consumed_wh'] = nonnegative(nested(data.get('energy'), 'consumption', 'eim', 'wattHoursToday'))
        if result['consumed_wh'] is None:
            errors.append(site['id'] + ': consumed energy unavailable')
        for period, field in [('seven_days', 'wattHoursSevenDays'), ('lifetime', 'wattHoursLifetime')]:
            result['consumed_' + period + '_wh'] = nonnegative(nested(data.get('energy'), 'consumption', 'eim', field))
        reports = data.get('consumption')
        if isinstance(reports, dict):
            reports = [reports]
        net = next((r for r in reports if isinstance(r, dict) and r.get('reportType') == 'net-consumption'), None) if isinstance(reports, list) else None
        result['imported_wh'] = nonnegative(nested(net, 'cumulative', 'whDlvdCum'))
        result['exported_wh'] = nonnegative(nested(net, 'cumulative', 'whRcvdCum'))
        cumulative = nested(net, 'cumulative')
        if isinstance(cumulative, dict):
            result['net_electrical'] = {key: num(cumulative.get(source)) for key, source in
                                        [('apparent_va','apprntPwr'), ('reactive_var','reactPwr'),
                                         ('power_factor','pwrFactor')]}
            power_factor = result['net_electrical']['power_factor']
            if power_factor is not None and not -1 <= power_factor <= 1:
                result['net_electrical']['power_factor'] = None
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
        grid = data.get('grid')
        if isinstance(grid, list):
            channels = [channel for report in grid if isinstance(report, dict) and isinstance(report.get('channels'), list)
                        for channel in report['channels'] if isinstance(channel, dict)]
            result['grid_phases'] = [
                {'phase': channel['phase'],
                 'voltage_v': nonnegative(channel.get('voltage')), 'current_a': nonnegative(channel.get('current')),
                 'frequency_hz': nonnegative(channel.get('freq')), 'active_w': num(channel.get('activePower')),
                 'reactive_var': num(channel.get('reactivePower'))}
                for channel in channels if channel.get('phase') in ('L1', 'L2', 'L3')]
        inventory = data.get('inventory')
        if isinstance(inventory, list):
            result['equipment'] = []
            for group in inventory:
                if not isinstance(group, dict) or group.get('type') not in ('ENCHARGE', 'ENPOWER') or not isinstance(group.get('devices'), list):
                    continue
                devices = [device for device in group['devices'] if isinstance(device, dict)]
                result['equipment'].append({'type': group['type'], 'count': len(devices),
                                            'communicating': sum(device.get('communicating') is True for device in devices),
                                            'unknown': sum(type(device.get('communicating')) is not bool for device in devices)})
    elif configs:
        errors.append('Select a site meter to show consumption and grid totals')
    else:
        errors.append('Add a controller to show energy totals')
    result['errors'] = errors
    return result


@app.get('/api/tariff')
async def tariff(tz: str = 'UTC'):
    # The viewer's timezone avoids asking the gateway for its own.
    site = next((g for g in state['gateways'] if g['site_meter']), None)
    if state['db'] is None or site is None:
        return {'available': False}
    try:
        zone = ZoneInfo(tz)
        raw = await connection(site).cached('tariff', CACHE_SECONDS['tariff'])
        schedule = raw.get('tariff') if isinstance(raw, dict) else None
        if not isinstance(schedule, dict):
            raise ValueError('Gateway did not supply a tariff')
        now = datetime.now(zone)
        today = now.date()
        periods = tariffs.bands(schedule, today - timedelta(days=1), 3, zone)
        current = next(((start, end, rate) for start, end, rate in periods if start <= now < end), None)
        if current is None:
            return {'available': False}
        sell = next((rate for start, end, rate in tariffs.day_segments(schedule, today, 'sell')
                     if start <= now.hour * 60 + now.minute < end), 0)
        week = datetime.combine(today - timedelta(days=6), datetime.min.time(), zone)
        # A reading covers the time until the next one; longer pauses are gaps, not usage.
        max_gap = max(60, 3 * state['config'].get('poll_seconds', POLL_SECONDS))
        minutes = state['db'].execute('''
            SELECT CAST(strftime('%s', timestamp) AS INTEGER) / 60 * 60 AS minute,
                   SUM(MAX(grid_w, 0) * seconds), SUM(MAX(-grid_w, 0) * seconds), SUM(seconds)
            FROM (SELECT timestamp, grid_w,
                         (julianday(LEAD(timestamp) OVER (ORDER BY timestamp)) - julianday(timestamp)) * 86400 AS seconds
                  FROM samples WHERE gateway_id=? AND timestamp>=?)
            WHERE grid_w IS NOT NULL AND seconds>0 AND seconds<=?
            GROUP BY minute''', (site['id'], week.astimezone(timezone.utc).isoformat(), max_gap)).fetchall()
        midnight = datetime.combine(today, datetime.min.time(), zone)
        code = nested(schedule, 'currency', 'code')
        return {'available': True, 'currency': code if isinstance(code, str) else None,
                'rate': current[2], 'sell': sell,
                # A flat tariff has no next change to report.
                'until': current[1].strftime('%H:%M') if current[1] - now <= timedelta(hours=24) else None,
                'bands': [{'start': start.isoformat(), 'end': end.isoformat(), 'rate': rate}
                          for start, end, rate in periods],
                'today': tariffs.costs(schedule, minutes, zone, midnight, now),
                'seven_days': tariffs.costs(schedule, minutes, zone, week, now)}
    except (RuntimeError, ValueError, KeyError, AttributeError, TypeError, sqlite3.Error) as error:
        log.warning('Tariff unavailable: %s', error)
        return {'available': False}


async def gateway_input(request, gateway_id=None):
    if request.headers.get('content-type', '').split(';')[0].strip().lower() != 'application/json':
        raise HTTPException(status_code=415, detail='Expected JSON')
    try:
        data = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail='Invalid JSON')
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail='Expected a gateway object')
    identifier = data.get('id', gateway_id)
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
        raise HTTPException(status_code=400, detail='Invalid API token')
    token = token.strip()
    if (not token and gateway_id is None) or len(token) > 8192 or any(ord(char) < 33 or ord(char) > 126 for char in token):
        raise HTTPException(status_code=400, detail='Enter a valid API token without spaces')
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
    previous_id = gateway_id if gateway_id is not None else gateway['id']
    existing = next((g for g in state['gateways'] if g['id'] == previous_id), None)
    if gateway_id is not None and not existing:
        raise HTTPException(status_code=404, detail='Gateway not found')
    renamed = gateway_id is not None and gateway['id'] != gateway_id
    if (gateway_id is None or renamed) and any(g['id'] == gateway['id'] for g in state['gateways']):
        raise HTTPException(status_code=409, detail='Gateway ID already exists')
    if existing and not gateway['token']:
        gateway['token'] = existing['token']
    try:
        with db:
            if renamed:
                # Recorded history follows the controller to its new ID.
                db.execute('UPDATE gateways SET id=? WHERE id=?', (gateway['id'], gateway_id))
                db.execute('UPDATE samples SET gateway_id=? WHERE gateway_id=?', (gateway['id'], gateway_id))
                db.execute('UPDATE phase_samples SET gateway_id=? WHERE gateway_id=?', (gateway['id'], gateway_id))
            if gateway['site_meter']:
                db.execute('UPDATE gateways SET site_meter=0')
            db.execute('INSERT OR REPLACE INTO gateways(id,type,host,token,verify_tls,site_meter) VALUES (?,?,?,?,?,?)',
                       (gateway['id'], gateway['type'], gateway['host'], gateway['token'], gateway['verify_tls'], gateway['site_meter']))
        for identifier in (previous_id, gateway['id']):
            state['latest'].pop(identifier, None)
            state['errors'].pop(identifier, None)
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
