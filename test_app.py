"""Tests voor instellingen en beveiliging. Uitvoeren: python test_app.py (ook in CI)."""
import os
import sys
import tempfile
import time
import traceback

# Tijdelijke database en .env-waarden, vóór het importeren van de modules
_tmp = tempfile.mkdtemp()
os.environ['DATABASE_FILE'] = os.path.join(_tmp, 'test.db')
os.environ['TIMEZONE'] = 'Europe/Madrid'
os.environ['DATA_RETENTION_DAYS'] = 'veel'      # ongeldig -> standaardwaarde
os.environ['DEBUG_LOGGING'] = 'True'
os.environ['APP_HOST'] = '127.0.0.1'            # wordt bewust niet overgenomen
os.environ['MODBUS_PORT'] = '/dev/ttyTEST0'
os.environ['MODBUS_SLAVE_ID'] = '7'
os.environ['MODBUS_PARITY'] = 'X'               # ongeldig -> standaardwaarde

import queue  # noqa: E402
import sqlite3  # noqa: E402
from datetime import datetime  # noqa: E402

import minimalmodbus  # noqa: E402
import serial  # noqa: E402
from flask import Flask  # noqa: E402

import alerts  # noqa: E402
import auth  # noqa: E402
import database  # noqa: E402
import devices  # noqa: E402
import modbus_reader  # noqa: E402
import mqtt_publisher  # noqa: E402
import settings  # noqa: E402
from translations import TRANSLATIONS  # noqa: E402

TRANSLATIONS_NL = TRANSLATIONS['nl']


def fresh_settings():
    """Lege database en cache, zoals een eerste start."""
    if os.path.exists(settings.DB_FILE):
        os.remove(settings.DB_FILE)
    settings._cache.clear()
    settings.load()
    devices._status.clear()
    alerts._rules_cache = None
    alerts._state.clear()
    alerts._offline.clear()
    alerts._first_seen.clear()
    alerts._mutes.clear()
    import zones
    zones._cache = None
    import report
    report._next_try = 0
    while not alerts._outbox.empty():
        alerts._outbox.get_nowait()


def make_client():
    app = Flask(__name__)
    auth.init_app(app)
    app.add_url_rule('/', 'index', lambda: 'dashboard')
    app.add_url_rule('/_dash-update-component', 'dash', lambda: 'data', methods=['POST'])
    auth._failures.clear()
    auth._sessions.clear()
    return app.test_client()


# --- settings -------------------------------------------------------------

def test_migration_from_env():
    fresh_settings()
    assert settings.get('timezone') == 'Europe/Madrid'
    assert settings.get('data_retention_days') == 0
    assert settings.get('debug_logging') is True
    assert settings.get('app_host') == '0.0.0.0'
    assert settings.get('default_language') == 'en'
    assert len(settings.get('secret_key')) == 64


def test_stored_values_win_over_env():
    fresh_settings()
    assert settings.save({'timezone': 'Asia/Tokyo'}) == {}
    settings._cache.clear()
    settings.load()
    assert settings.get('timezone') == 'Asia/Tokyo'


def test_validation():
    fresh_settings()
    assert settings.save({'timezone': 'Mars/Base'}) == {'timezone': 'err_timezone'}
    assert settings.save({'data_retention_days': -1}) == {'data_retention_days': 'err_range'}
    assert settings.save({'data_retention_days': '1.5'}) == {'data_retention_days': 'err_type'}
    assert settings.save({'app_port': None}) == {'app_port': 'err_required'}
    assert settings.save({'default_language': 'xx'}) == {'default_language': 'err_choice'}
    assert settings.save({'app_host': 'bad host!'}) == {'app_host': 'err_host'}
    assert settings.save({'admin_password_hash': 'x'}) == {'admin_password_hash': 'err_unknown'}
    assert settings.save({'app_host': 'sensor-01.local', 'app_port': '8080', 'default_language': 'ES'}) == {}
    assert settings.get('app_port') == 8080 and settings.get('default_language') == 'es'
    assert settings.save({'debug_logging': []}) == {} and settings.get('debug_logging') is False
    assert settings.save({'debug_logging': ['on']}) == {} and settings.get('debug_logging') is True


def test_save_is_all_or_nothing():
    fresh_settings()
    errors = settings.save({'timezone': 'Asia/Tokyo', 'app_port': 99999})
    assert errors == {'app_port': 'err_range'}
    assert settings.get('timezone') == 'Europe/Madrid'
    settings._cache.clear()
    settings.load()
    assert settings.get('timezone') == 'Europe/Madrid'


def test_public_values_hide_secrets():
    fresh_settings()
    auth.set_password('geheim123', 'geheim123')
    public = settings.public_values()
    assert 'admin_password_hash' not in public and 'secret_key' not in public


def test_reset_password_keeps_other_settings():
    fresh_settings()
    settings.save({'timezone': 'Asia/Tokyo'})
    auth.set_password('geheim123', 'geheim123')
    settings.delete_internal('admin_password_hash')
    settings._cache.clear()
    settings.load()
    assert not auth.has_password()
    assert settings.get('timezone') == 'Asia/Tokyo'


# --- auth -----------------------------------------------------------------

def test_password_rules():
    fresh_settings()
    assert auth.set_password('kort', 'kort') == 'err_password_short'
    assert auth.set_password('geheim123', 'geheim124') == 'err_password_mismatch'
    assert auth.set_password('geheim123', 'geheim123') is None
    assert 'geheim123' not in settings.get('admin_password_hash')
    assert auth.change_password('fout', 'nieuw12345', 'nieuw12345') == 'err_password_wrong'
    assert auth.change_password('geheim123', 'nieuw12345', 'nieuw12345') is None


def test_setup_then_login_flow():
    fresh_settings()
    client = make_client()
    assert client.get('/login').status_code == 302          # nog geen wachtwoord -> /setup
    r = client.post('/setup', data={'password': 'geheim123', 'repeat': 'geheim123', 'next': '/?tab=settings'})
    assert r.status_code == 302 and r.headers['Location'].endswith('/?tab=settings')
    assert client.get('/setup').status_code == 302          # setup kan maar één keer
    client.get('/logout')
    assert client.post('/login', data={'password': 'fout'}).status_code == 401
    r = client.post('/login', data={'password': 'geheim123', 'next': '/\t/evil.example'})
    assert r.status_code == 302 and r.headers['Location'] == '/'   # geen open redirect


def test_login_throttling():
    fresh_settings()
    auth.set_password('geheim123', 'geheim123')
    client = make_client()
    for _ in range(auth.MAX_FAILURES):
        assert client.post('/login', data={'password': 'fout'}).status_code == 401
    assert client.post('/login', data={'password': 'geheim123'}).status_code == 429


def test_guard_settings_mode_keeps_dashboard_public():
    fresh_settings()
    auth.set_password('geheim123', 'geheim123')
    client = make_client()
    assert client.get('/').status_code == 200
    assert client.post('/_dash-update-component').status_code == 200


def test_guard_app_mode_requires_login():
    fresh_settings()
    auth.set_password('geheim123', 'geheim123')
    settings.save({'auth_mode': 'app'})
    client = make_client()
    r = client.get('/')
    assert r.status_code == 302 and '/login' in r.headers['Location']
    assert client.post('/_dash-update-component').status_code == 401
    client.post('/login', data={'password': 'geheim123'})
    assert client.get('/').status_code == 200
    assert client.post('/_dash-update-component').status_code == 200


def test_session_expires():
    fresh_settings()
    auth.set_password('geheim123', 'geheim123')
    settings.save({'auth_mode': 'app', 'session_timeout_minutes': 5})
    client = make_client()
    client.post('/login', data={'password': 'geheim123'})
    for entry in auth._sessions.values():
        entry['last_seen'] = time.time() - 6 * 60   # server-side, de client kan dit niet verlengen
    assert client.get('/').status_code == 302


def test_logout_revokes_copied_cookie():
    fresh_settings()
    auth.set_password('geheim123', 'geheim123')
    settings.save({'auth_mode': 'app'})
    client = make_client()
    client.post('/login', data={'password': 'geheim123'})
    with client.session_transaction() as sess:
        stolen = dict(sess)
    client.get('/logout')
    with client.session_transaction() as sess:
        sess.update(stolen)
    assert client.get('/').status_code == 302


def test_password_change_revokes_other_sessions():
    fresh_settings()
    auth.set_password('geheim123', 'geheim123')
    settings.save({'auth_mode': 'app'})
    client, other = make_client(), None
    app = client.application
    other = app.test_client()
    client.post('/login', data={'password': 'geheim123'})
    other.post('/login', data={'password': 'geheim123'})
    with app.test_request_context():
        from flask import session
        with client.session_transaction() as sess:
            session['sid'] = sess['sid']
        assert auth.change_password('geheim123', 'nieuw12345', 'nieuw12345') is None
    assert client.get('/').status_code == 200
    assert other.get('/').status_code == 302


def test_reset_password_revokes_sessions():
    fresh_settings()
    auth.set_password('geheim123', 'geheim123')
    settings.save({'auth_mode': 'app'})
    client = make_client()
    client.post('/login', data={'password': 'geheim123'})
    settings.delete_internal('admin_password_hash')
    auth.set_password('anders1234', 'anders1234')        # nieuw wachtwoord via /setup
    assert client.get('/').status_code == 302


def test_global_cap_blocks_new_clients_but_not_trusted_browser():
    fresh_settings()
    auth.set_password('geheim123', 'geheim123')
    admin = make_client()
    admin.post('/login', data={'password': 'geheim123'})   # eerder ingelogd: vertrouwde browser
    admin.get('/logout')
    now = time.time()
    for i in range(auth.MAX_FAILURES_GLOBAL):              # aanval vanaf veel adressen
        auth._failures[f'10.0.{i // 250}.{i % 250}'] = [now]
    attacker = admin.application.test_client()
    assert attacker.post('/login', data={'password': 'geheim123'}).status_code == 429   # nieuwe browser: geblokkeerd
    assert admin.post('/login', data={'password': 'geheim123'}).status_code == 302     # vertrouwde browser: ok
    forged = admin.application.test_client()
    forged.set_cookie(auth.TRUSTED_COOKIE, 'vervalst')
    assert forged.post('/login', data={'password': 'geheim123'}).status_code == 429


def test_stolen_trusted_cookie_is_limited_across_addresses():
    fresh_settings()
    auth.set_password('geheim123', 'geheim123')
    admin = make_client()
    admin.post('/login', data={'password': 'geheim123'})
    stolen = admin.get_cookie(auth.TRUSTED_COOKIE).value
    now = time.time()
    for i in range(auth.MAX_FAILURES_GLOBAL):
        auth._failures[f'10.0.{i // 250}.{i % 250}'] = [now]
    codes = []
    for i in range(auth.MAX_FAILURES + 2):                  # elke poging vanaf een ander adres
        attacker = admin.application.test_client()
        attacker.set_cookie(auth.TRUSTED_COOKIE, stolen)
        codes.append(attacker.post('/login', data={'password': 'fout'},
                                   environ_base={'REMOTE_ADDR': f'198.51.100.{i}'}).status_code)
    assert codes[:auth.MAX_FAILURES] == [401] * auth.MAX_FAILURES and set(codes[auth.MAX_FAILURES:]) == {429}


def test_trusted_cookie_invalid_after_password_change():
    fresh_settings()
    auth.set_password('geheim123', 'geheim123')
    admin = make_client()
    admin.post('/login', data={'password': 'geheim123'})
    auth.set_password('nieuw12345', 'nieuw12345')
    with admin.application.test_request_context(headers={'Cookie': f"{auth.TRUSTED_COOKIE}={admin.get_cookie(auth.TRUSTED_COOKIE).value}"}):
        assert auth._trusted_browser_id() is None


def test_login_racing_password_change_is_not_upgraded():
    fresh_settings()
    auth.set_password('geheim123', 'geheim123')
    settings.save({'auth_mode': 'app'})
    client = make_client()
    old_hash = settings.get('admin_password_hash')
    auth.set_password('nieuw12345', 'nieuw12345')          # wijziging tussen controle en sessiestart
    with client.application.test_request_context():
        auth._start_session(old_hash)
        from flask import session
        assert not auth.is_logged_in()
        assert session.get('sid') not in auth._sessions


def test_no_open_redirect():
    for target in ['//evil.example', '/\\evil.example', '/\t/evil.example', 'https://evil.example', 'javascript:alert(1)',
                   '/\n/evil.example', ' /x']:
        assert auth._safe_next(target) == '/', target
    assert auth._safe_next('/?tab=settings') == '/?tab=settings'


def test_ipv6_clients_grouped_per_64():
    assert auth._client_key('2001:db8::1') == auth._client_key('2001:db8::ffff:1234')
    assert auth._client_key('2001:db8:0:1::1') != auth._client_key('2001:db8::1')
    assert auth._client_key('::ffff:192.0.2.7') == '192.0.2.7'


# --- bussen en devices ------------------------------------------------------

def bus(name='Bus 1', port='/dev/ttyUSB0', **extra):
    return {'name': name, 'port': port, 'baudrate': 9600, 'bytesize': 8, 'parity': 'N', 'stopbits': 1,
            'timeout': 0.5, 'enabled': True, **extra}


def device(name='Sensor 1', bus_name='Bus 1', slave_id=1, **extra):
    return {'name': name, 'bus': bus_name, 'slave_id': slave_id, 'function_code': 4, 'register_temp': 1,
            'register_humidity': 2, 'scale_temp': 0.1, 'scale_humidity': 0.1, 'enabled': True, **extra}


def test_devices_migration_from_env():
    fresh_settings()
    devices.init_devices()
    buses, devs = devices.load_config()
    assert len(buses) == 1 and buses[0]['port'] == '/dev/ttyTEST0' and buses[0]['parity'] == 'N'
    assert len(devs) == 1 and devs[0]['slave_id'] == 7 and devs[0]['name'] == 'Sensor 1' and devs[0]['bus'] == 'Bus 1'
    devices.init_devices()                                   # tweede start: niets dubbel
    assert len(devices.load_config()[1]) == 1


def test_devices_validation():
    fresh_settings()
    ok = devices.save_config([bus(), bus('Bus 2', '/dev/ttyUSB1')],
                             [device(), device('Sensor 2', slave_id=2), device('Sensor 3', 'Bus 2', slave_id=1)])
    assert ok == {}                                          # zelfde slave id op andere bus mag
    errors = devices.save_config([bus(), bus('bus 1', '/dev/ttyUSB0', baudrate=1234)],
                                 [device(), device('SENSOR 1', slave_id=1), device('X', 'Bus 9'), device('Y', slave_id=300)])
    assert errors['buses'] == {1: {'name': 'err_duplicate', 'port': 'err_duplicate', 'baudrate': 'err_choice'}}
    assert errors['devices'][1] == {'name': 'err_duplicate', 'slave_id': 'err_duplicate'}
    assert errors['devices'][2] == {'bus': 'err_bus_unknown'}
    assert errors['devices'][3] == {'slave_id': 'err_range'}
    assert len(devices.load_config()[1]) == 3                # niets opgeslagen bij fouten
    assert devices.save_config([bus()], [device(scale_temp=0)])['devices'][0] == {'scale_temp': 'err_range'}
    assert devices.save_config([bus()], [device(name='')])['devices'][0] == {'name': 'err_required'}


def test_devices_ids_stable_on_rename_and_swap():
    fresh_settings()
    devices.save_config([bus()], [device('A', slave_id=1), device('B', slave_id=2)])
    buses, devs = devices.load_config()
    a, b = devs
    # Namen en slave ids omwisselen, bus hernoemen: ids blijven, geen UNIQUE fout
    assert devices.save_config([{**buses[0], 'name': 'Hal'}],
                               [{**a, 'name': 'B', 'slave_id': 2, 'bus': 'Hal'},
                                {**b, 'name': 'A', 'slave_id': 1, 'bus': 'Hal'}]) == {}
    after = {d['id']: d for d in devices.load_config()[1]}
    assert after[a['id']]['name'] == 'B' and after[b['id']]['name'] == 'A' and after[a['id']]['bus'] == 'Hal'
    version = devices.version()
    assert devices.save_config(devices.load_config()[0], [after[a['id']]]) == {}   # B verwijderd
    assert [d['id'] for d in devices.load_config()[1]] == [a['id']] and devices.version() == version + 1


def test_measurement_tables_get_device_column():
    fresh_settings()
    conn = sqlite3.connect(settings.DB_FILE)
    conn.execute('CREATE TABLE measurements_20250101 (id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp INTEGER NOT NULL, '
                 'temperature REAL NOT NULL, humidity REAL NOT NULL, dewpoint REAL, absolute_humidity REAL)')
    conn.execute('INSERT INTO measurements_20250101 (timestamp, temperature, humidity) VALUES (1735725600, 20.5, 50)')
    conn.commit()
    conn.close()
    database.init_database()
    conn = sqlite3.connect(settings.DB_FILE)
    assert conn.execute('SELECT device_id FROM measurements_20250101').fetchone() == (1,)
    conn.execute('INSERT INTO measurements_20250101 (timestamp, temperature, humidity, device_id) VALUES (1735725601, 9, 9, 2)')
    query, _ = database.build_union_query(conn.cursor(), ['timestamp', 'temperature'], device_id=2)
    assert conn.execute(query).fetchall() == [(1735725601, 9.0)]
    conn.close()


class FakeInstrument:
    """Sensor met signed 16-bit registers; raise = geen antwoord."""

    def __init__(self, registers=None, fail=False):
        self.registers, self.fail = registers or {}, fail
        self.serial = type('S', (), {'close': lambda self: None})()

    def read_register(self, register, decimals, functioncode, signed=False):
        assert signed and decimals == 0
        if self.fail:
            raise minimalmodbus.NoResponseError('No communication with the instrument (no answer)')
        return self.registers[register]

    def read_registers(self, register, count, functioncode):
        if self.fail:
            raise minimalmodbus.NoResponseError('No communication with the instrument (no answer)')
        return [self.registers[register + i] & 0xFFFF for i in range(count)]


def test_poller_decodes_data_type_and_byte_order():
    """32-bit float met verwisselde woorden (CDAB) en 16-bit unsigned met verwisselde bytes (DCBA)."""
    fresh_settings()
    q = queue.Queue()
    dev = {**device('Float', register_temp=1, register_humidity=3, scale_temp=1, scale_humidity=1,
                    data_type='float32', byte_order='CDAB'), 'id': 1}
    poller = modbus_reader.BusPoller({**bus(), 'id': 1}, [dev], q)
    poller.poll(FakeInstrument({1: 0x0000, 2: 0x41AC, 3: 0x0000, 4: 0x425D}), dev)   # 21.5 °C, 55.25 %
    assert q.get_nowait()[1:3] == (21.5, 55.25)
    dev = {**device('Swap', data_type='uint16', byte_order='DCBA'), 'id': 1}
    poller.poll(FakeInstrument({1: 0x2C01, 2: 0x2602}), dev)                         # 0x012C = 30.0, 0x0226 = 55.0
    assert q.get_nowait()[1:3] == (30.0, 55.0)
    assert devices.validate_config([bus()], [device(data_type='int64')])[2] == {'devices': {0: {'data_type': 'err_choice'}}}


def test_poller_reads_signed_scaled_values_and_isolates_failures():
    fresh_settings()
    q = queue.Queue()
    dev_ok = {**device('Koelcel'), 'id': 1}
    dev_bad = {**device('Kapot', slave_id=2), 'id': 2}
    dev_range = {**device('Raar', slave_id=3), 'id': 3}
    poller = modbus_reader.BusPoller({**bus(), 'id': 1}, [dev_bad, dev_ok, dev_range], q)
    poller.poll(FakeInstrument(fail=True), dev_bad)
    poller.poll(FakeInstrument({1: -55, 2: 873}), dev_ok)          # -5.5 °C, 87.3 %
    poller.poll(FakeInstrument({1: 2000, 2: 500}), dev_range)       # 200 °C: buiten bereik
    row = q.get_nowait()
    assert row[1:3] == (-5.5, 87.3) and row[5] == 1 and q.empty()
    assert devices.status(1)['temperature'] == -5.5 and devices.status(1)['error'] is None
    assert 'no answer' in devices.status(2)['error'] and 'out of range' in devices.status(3)['error']


def test_scan_bus_finds_responding_slaves():
    """Scan: welke slave-adressen antwoorden (met waarden), zonder het uitlezen van dezelfde poort te storen."""
    sensors = {1: FakeInstrument({1: 182, 2: 667}), 5: FakeInstrument({1: -12, 2: 900})}
    opened = []

    def factory(bus_cfg, dev):
        opened.append(dev['slave_id'])
        return sensors.get(dev['slave_id'], FakeInstrument(fail=True))
    found = modbus_reader.scan_bus({**bus(), 'id': 1}, range(1, 7), factory)
    assert opened == [1, 2, 3, 4, 5, 6]
    assert found == [{'slave_id': 1, 'temperature': 18.2, 'humidity': 66.7},
                     {'slave_id': 5, 'temperature': -1.2, 'humidity': 90.0}]
    assert not modbus_reader.port_lock('/dev/ttyUSB0').locked()


def test_poller_waits_while_port_is_scanned():
    fresh_settings()
    q = queue.Queue()
    lock = modbus_reader.port_lock('/dev/ttyUSB0')
    poller = modbus_reader.BusPoller({**bus(), 'id': 1}, [{**device(), 'id': 1}], q,
                                     lambda bus_cfg, dev: FakeInstrument({1: 200, 2: 500}))
    with lock:                                   # scan bezig
        poller.start()
        time.sleep(0.6)
        assert q.empty() and '/dev/ttyUSB0' in modbus_reader._active_ports
    time.sleep(0.6)
    poller.stop()
    poller.join(timeout=3)
    assert not q.empty() and '/dev/ttyUSB0' not in modbus_reader._active_ports


def test_scan_button_requires_login_and_lists_results():
    import dash
    import settings_ui
    fresh_settings()
    devices.init_devices()
    app = dash.Dash(__name__, suppress_callback_exceptions=True)
    settings_ui.register_settings_callbacks(app)
    scan = next(e['callback'].__wrapped__ for e in app.callback_map.values()
                if getattr(e['callback'], '__wrapped__', None) and e['callback'].__wrapped__.__name__ == 'scan_bus_now')
    original_scan, original_login = modbus_reader.scan_bus, auth.is_logged_in
    calls = []
    modbus_reader.scan_bus = lambda bus_cfg, ids: calls.append(bus_cfg['port']) or [
        {'slave_id': 1, 'temperature': 18.2, 'humidity': 66.7}, {'slave_id': 3, 'error': 'Illegal data address'}]
    try:
        with app.server.test_request_context():
            assert scan(1, 'Bus 1', 'nl') == TRANSLATIONS_NL['settings_locked'] and calls == []
            auth.is_logged_in = lambda: True
            result = str(scan(1, 'Bus 1', 'nl'))
    finally:
        modbus_reader.scan_bus, auth.is_logged_in = original_scan, original_login
    assert calls == ['/dev/ttyTEST0'] and '18.2' in result and 'Illegal data address' in result


def test_settings_page_has_scan_button():
    import settings_ui
    fresh_settings()
    devices.init_devices()
    original, auth.is_logged_in = auth.is_logged_in, lambda: True
    try:
        page = str(settings_ui.render_settings('nl'))
    finally:
        auth.is_logged_in = original
    assert 'scan-bus-btn' in page and 'scan-bus-select' in page and 'scan-result' in page


def test_poller_survives_missing_interface():
    fresh_settings()
    calls = []

    def missing_port(bus_cfg, dev):
        calls.append(1)
        raise serial.SerialException('could not open port /dev/ttyUSB9')
    poller = modbus_reader.BusPoller({**bus(), 'id': 1}, [{**device(), 'id': 1}], queue.Queue(), missing_port)
    poller.start()
    time.sleep(1.5)
    poller.stop()
    poller.join(timeout=3)
    assert not poller.is_alive() and len(calls) >= 2           # opnieuw geprobeerd, thread niet gecrasht
    assert 'could not open port' in devices.status(1)['error']


def test_writer_stores_device_and_splits_days():
    fresh_settings()
    database.init_database()
    writer = modbus_reader.Writer(queue.Queue())
    day1, day2 = int(datetime(2026, 10, 13, 23, 59, 59).timestamp()), int(datetime(2026, 10, 14, 0, 0, 1).timestamp())
    writer.buffer = [(day1, 20.0, 50.0, 10.0, 8.6, 3), (day2, 21.0, 51.0, 11.2, 9.1, 4)]
    conn = sqlite3.connect(settings.DB_FILE)
    writer.flush(conn)
    assert writer.buffer == []
    assert conn.execute('SELECT device_id FROM measurements_20261013').fetchall() == [(3,)]
    assert conn.execute('SELECT device_id FROM measurements_20261014').fetchall() == [(4,)]
    conn.close()


def test_graph_data_is_averaged_in_sqlite():
    """Grafiek krijgt gemiddelden per interval en het totaal aantal metingen, niet alle ruwe rijen."""
    import callbacks
    fresh_settings()
    database.init_database()
    conn = sqlite3.connect(settings.DB_FILE)
    table = database.get_table_name()
    start = int(time.time()) // 300 * 300 - 600  # twee volle intervallen van 5 minuten
    conn.executemany(f'INSERT INTO {table} (timestamp, temperature, humidity, dewpoint, absolute_humidity, device_id) '
                     'VALUES (?, ?, 50, NULL, NULL, ?)',
                     [(start + s, 20 + s // 300, d) for s in range(600) for d in (1, 2)])
    conn.commit()
    conn.close()
    df, bucket = callbacks.graph_data(1440)
    assert bucket == 300
    assert len(df) == 4 and df['n'].sum() == 1200
    assert sorted(df[df['device_id'] == 1]['temperature']) == [20, 21]
    df, _ = callbacks.graph_data(1440, device_id=2)
    assert set(df['device_id']) == {2}


def test_settings_callbacks_require_login():
    """Settings callbacks geven zonder login geen configuratie, poorten of status terug."""
    import dash
    import settings_ui
    fresh_settings()
    devices.init_devices()
    auth.set_password('geheim123', 'geheim123')
    app = dash.Dash(__name__, suppress_callback_exceptions=True)
    auth.init_app(app.server)
    settings_ui.register_settings_callbacks(app)
    callbacks = {}
    for entry in app.callback_map.values():
        fn = getattr(entry['callback'], '__wrapped__', None)
        if fn:
            callbacks[fn.__name__] = fn
    with app.server.test_request_context():
        assert callbacks['edit_buses'](1, [], [], 'nl') is dash.no_update
        assert callbacks['check_for_update'](1, 'nl')[0] == TRANSLATIONS_NL['settings_locked']
        assert callbacks['edit_devices'](1, [], [], [], 'nl') is dash.no_update
        assert callbacks['update_bus_choices'](['Bus 1']) is dash.no_update
        assert callbacks['refresh_device_status'](3, 'settings', 'nl') is dash.no_update
        assert all(v is dash.no_update for v in callbacks['show_modbus_errors'](1, [], [], [], [], 'nl'))
        errors, status, _ = callbacks['save_settings'](1, [], 'nl', [], [], [], [])
        assert errors is dash.no_update and status == TRANSLATIONS_NL['settings_locked']
        assert callbacks['change_password'](1, 'x', 'y', 'y', 'nl')[0] == TRANSLATIONS_NL['settings_locked']
        assert 'admin' not in str(callbacks['show_settings']('settings', 'nl'))   # alleen het inlogscherm
        assert callbacks['edit_rules'](1, [], [], 'nl') is dash.no_update
        assert callbacks['edit_zones']([], [], 'nl') is dash.no_update
        assert callbacks['send_test'](1, 0, [], 'nl') == TRANSLATIONS_NL['settings_locked']
        assert callbacks['refresh_alert_log'](5, 'settings', 'nl') is dash.no_update
        assert callbacks['test_mqtt'](1, [], 'nl') == TRANSLATIONS_NL['settings_locked']
        assert callbacks['refresh_mqtt_status'](3, 'settings', 'nl') is dash.no_update
    assert set(callbacks) >= {'edit_buses', 'edit_devices', 'update_bus_choices', 'refresh_device_status',
                              'show_modbus_errors', 'save_settings', 'change_password', 'show_settings',
                              'edit_rules', 'edit_zones', 'send_test', 'refresh_alert_log', 'test_mqtt', 'refresh_mqtt_status'}


def components(node):
    """Alle Dash componenten in een boom."""
    yield node
    children = getattr(node, 'children', None)
    for child in children if isinstance(children, (list, tuple)) else [children]:
        if hasattr(child, 'to_plotly_json'):
            yield from components(child)


def test_config_forms_round_trip():
    """Bussen, sensoren en regels zijn gewone formuliervelden; terug uitgelezen leveren ze dezelfde rijen."""
    import settings_ui
    from dash import html
    names = setup_alerts([{'scope': 0, 'metric': 'humidity', 'max_value': 70, 'level': 'warning', 'enabled': 'true'}])
    t = TRANSLATIONS['nl']
    rows = {}
    for table in ('buses', 'devices', 'rules'):
        form = html.Div(settings_ui.row_form(table, settings_ui.table_rows(table), t))
        assert not any(type(c).__name__ == 'DataTable' for c in components(form))
        fields = [c for c in components(form) if isinstance(getattr(c, 'id', None), dict) and c.id.get('type') == 'cfg']
        rows[table] = settings_ui.collect([{'id': c.id, 'value': c.value} for c in fields])
    assert [d['name'] for d in rows['devices']] == ['Koelcel', 'Kas'] and rows['devices'][0]['enabled'] == 'true'
    assert rows['devices'][0]['id'] == names['Koelcel']['id']
    assert devices.validate_config(rows['buses'], rows['devices'])[2] == {}
    assert alerts.validate_rules(rows['rules'])[1] == {} and rows['rules'][0]['level'] == 'warning'


def test_zone_form_round_trip():
    """Zones in Settings: eigenschappen bewerken, de vorm (in het houtdiagram gemaakt) blijft behouden."""
    import settings_ui
    import zones
    from dash import html
    setup_alerts([])
    assert zones.save([
        {'scope': 0, 'name': 'Comfort', 'color': 'green', 'mode': 'keep_inside', 'level': 'warning',
         'temp_min': 18, 'temp_max': 24, 'rh_min': 40, 'rh_max': 60, 'enabled': 'true'},
        {'scope': 0, 'name': 'Getekend', 'color': 'red', 'mode': 'keep_outside', 'level': 'alarm', 'shape': 'polygon',
         'points': '[[10, 80], [30, 85], [20, 95]]', 'enabled': 'true'}]) == {}
    form = html.Div(settings_ui.row_form('zones', settings_ui.table_rows('zones'), TRANSLATIONS['nl']))
    fields = [c for c in components(form) if isinstance(getattr(c, 'id', None), dict) and c.id.get('type') == 'cfg']
    assert not any(c.id['field'] in ('temp_min', 'temp_max', 'rh_min', 'rh_max') for c in fields)
    assert str(form).count(TRANSLATIONS_NL['zone_shape_in_diagram']) == 2
    original, auth.is_logged_in = auth.is_logged_in, lambda: True
    try:
        assert 'add-zone' not in str(settings_ui.render_settings('nl'))       # nieuwe zone: in het houtdiagram
    finally:
        auth.is_logged_in = original
    rows = settings_ui.collect([{'id': c.id, 'value': c.value} for c in fields])
    assert zones.save(rows) == {}
    assert [z['points'] for z in zones.load()] == [[[18.0, 40.0], [24.0, 40.0], [24.0, 60.0], [18.0, 60.0]],
                                                   [[10.0, 80.0], [30.0, 85.0], [20.0, 95.0]]]


def test_sensor_form_has_data_type_and_byte_order():
    import settings_ui
    from dash import html
    setup_alerts([])
    form = html.Div(settings_ui.row_form('devices', settings_ui.table_rows('devices'), TRANSLATIONS['nl']))
    fields = {c.id['field']: c for c in components(form)
              if isinstance(getattr(c, 'id', None), dict) and c.id.get('type') == 'cfg' and c.id['row'] == 0}
    assert fields['data_type'].value == 'int16' and fields['byte_order'].value == 'ABCD'
    assert [o['value'] for o in fields['data_type'].options] == devices.DEVICE_FIELDS['data_type']['choices']
    assert [o['value'] for o in fields['byte_order'].options] == devices.DEVICE_FIELDS['byte_order']['choices']


def test_zones_rectangle_and_free_shape():
    """Zone = veelhoek in temperatuur × RV; rechthoek uit min/max of vrij getekend."""
    import zones
    names = setup_alerts([])
    kas = names['Kas']['id']
    rect = {'scope': 0, 'name': 'Comfort', 'color': 'green', 'mode': 'keep_inside', 'level': 'warning',
            'temp_min': 18, 'temp_max': 24, 'rh_min': 40, 'rh_max': 60, 'enabled': 'true'}
    free = {'scope': kas, 'name': 'Schimmel', 'color': 'red', 'mode': 'keep_outside', 'level': 'alarm',
            'shape': 'polygon', 'points': '[[10, 80], [30, 80], [30, 100], [10, 100]]', 'enabled': 'true'}
    assert zones.validate([{**rect, 'temp_min': 30}])[1] == {0: {'temp_max': 'err_min_max'}}
    assert zones.validate([{**rect, 'color': 'pink'}])[1] == {0: {'color': 'err_choice'}}
    assert zones.save([rect, free]) == {}
    comfort, mold = zones.load()
    assert comfort['points'] == [[18.0, 40.0], [24.0, 40.0], [24.0, 60.0], [18.0, 60.0]]
    assert zones.contains(comfort, 20, 50) and not zones.contains(comfort, 20, 70)
    assert zones.contains(mold, 20, 90) and not zones.contains(mold, 20, 60)
    assert [z['name'] for z in zones.effective(kas)] == ['Comfort', 'Schimmel']
    assert [z['name'] for z in zones.effective(names['Koelcel']['id'])] == ['Comfort']


def test_zone_alarms_on_leaving_and_entering():
    import zones
    names = setup_alerts([])
    assert settings.save({'alert_delay_seconds': 0}) == {}
    assert zones.save([
        {'scope': 0, 'name': 'Comfort', 'color': 'green', 'mode': 'keep_inside', 'level': 'warning',
         'temp_min': 18, 'temp_max': 24, 'rh_min': 40, 'rh_max': 60, 'enabled': 'true'},
        {'scope': 0, 'name': 'Schimmel', 'color': 'red', 'mode': 'keep_outside', 'level': 'alarm',
         'temp_min': 10, 'temp_max': 30, 'rh_min': 80, 'rh_max': 100, 'enabled': 'true'}]) == {}
    cel = names['Koelcel']
    alerts.evaluate(cel, {'temperature': 20.0, 'humidity': 50.0}, now=1)
    assert outbox_texts() == []
    alerts.evaluate(cel, {'temperature': 20.0, 'humidity': 85.0}, now=2)
    texts = outbox_texts()
    assert len(texts) == 2 and any('buiten zone Comfort' in x for x in texts) and any('in zone Schimmel' in x for x in texts)
    assert alerts.device_status(cel['id']) == ('alarm', {'zone': 'alarm'})
    alerts.evaluate(cel, {'temperature': 20.0, 'humidity': 50.0}, now=3)
    assert len(outbox_texts()) == 2 and alerts.device_status(cel['id'])[0] == 'ok'


def test_zones_only_in_wood_diagram():
    """Zones horen bij het houtdiagram (temperatuur × RV); het Mollier-diagram toont alleen de vaste comfortzone."""
    import callbacks
    import layout
    import zones
    from dash import Dash
    setup_alerts([])
    assert settings.save({'show_wood': ['on']}) == {}
    assert zones.save([{'scope': 0, 'name': 'Opslag', 'color': 'blue', 'mode': 'none', 'level': 'alarm',
                        'temp_min': 10, 'temp_max': 20, 'rh_min': 50, 'rh_max': 70, 'enabled': 'true'}]) == {}
    app = Dash(__name__)
    callbacks.register_callbacks(app)
    mollier = run_callback(app, 'psychrometric-chart.figure', 0, 'nl', 0, trigger='selected-language.data')
    assert 'Opslag' not in [trace.name for trace in mollier.data]
    assert 'draw-zone-btn' not in str(layout.create_layout())
    wood = run_callback(app, 'wood-chart.figure', 0, 'nl', 0, None, 'dashboard', trigger='selected-language.data')
    zone = next(trace for trace in wood.data if trace.name == 'Opslag')
    assert zone.fill == 'toself' and zone.line.color == zones.COLORS['blue']


def test_zone_editor_add_save_edit_delete():
    """Zone-editor in het houtdiagram: nieuw = vierkant, hoeken/middenbollen slepen (JS), opslaan alleen ingelogd."""
    import callbacks
    import layout
    import zones
    from dash import Dash
    setup_alerts([])
    assert settings.save({'show_wood': ['on']}) == {}
    rendered = str(layout.create_layout())
    for component_id in ('zone-add-btn', 'zone-edit-select', 'zone-edit-bar', 'zone-edit-points'):
        assert component_id in rendered, component_id
    app = Dash(__name__)
    callbacks.register_callbacks(app)
    start = '..zone-edit.data...zone-edit-bar.style'
    edit, bar, *_ = run_callback(app, start, 1, None, 0, 'nl', trigger='zone-add-btn.n_clicks')
    assert edit['id'] is None and len(edit['points']) == 4 and bar == {}            # begint als vierkant
    shape = edit['points'][:2] + [[22.0, 70.0]] + edit['points'][2:]                 # middenbol versleept: vijfhoek
    finish = 'zone-edit-msg.children'
    fields = ('Nat', 0, 'keep_outside', 'alarm', 'red', 'nl')
    with app.server.test_request_context():
        msg = run_callback(app, finish, 1, 0, 0, edit, shape, *fields, trigger='zone-save-btn.n_clicks')[0]
        assert msg == TRANSLATIONS_NL['draw_login'] and zones.load() == []        # dashboard kan publiek zijn
        original, auth.is_logged_in = auth.is_logged_in, lambda: True
        try:
            msg, edit_after, bar_after, *_ = run_callback(app, finish, 1, 0, 0, edit, shape, *fields,
                                                          trigger='zone-save-btn.n_clicks')
            zone = zones.load()[0]
            assert msg == TRANSLATIONS_NL['draw_saved'] and edit_after is None and bar_after == {'display': 'none'}
            assert zone['points'] == shape and zone['name'] == 'Nat' and zone['mode'] == 'keep_outside'
            edit, bar, name, *_ = run_callback(app, start, 0, zone['id'], 0, 'nl', trigger='zone-edit-select.value')
            assert edit == {'id': zone['id'], 'points': shape} and name == 'Nat'           # bestaande zone bewerken
            run_callback(app, finish, 0, 1, 0, edit, None, *fields, trigger='zone-delete-btn.n_clicks', value=1)
            assert zones.load() == []
        finally:
            auth.is_logged_in = original


def test_zone_editing_redraw_is_not_overwritten_by_the_interval():
    """Editor open: eigen callback tekent het diagram zonder de zone in bewerking; de seconde-tik doet niets.

    Dash vervangt een lopend verzoek door een nieuwer verzoek van dezelfde callback: zat het hertekenen in de
    ververs-callback, dan overschreef de tik het steeds (de oude zone bleef onder de editor staan).
    """
    import callbacks
    import zones
    from dash import Dash
    setup_alerts([])
    assert settings.save({'show_wood': ['on']}) == {}
    assert zones.save([{'scope': 0, 'name': 'Opslag', 'color': 'blue', 'mode': 'none', 'level': 'alarm',
                        'temp_min': 10, 'temp_max': 20, 'rh_min': 50, 'rh_max': 70, 'enabled': 'true'}]) == {}
    editing = {'id': zones.load()[0]['id'], 'points': [[10, 50], [20, 50], [20, 70], [10, 70]]}
    app = Dash(__name__)
    callbacks.register_callbacks(app)
    key = next(k for k, v in app.callback_map.items()
               if 'wood-chart.figure' in k and [i['id'] for i in v['inputs']] == ['zone-edit'])
    fig = app.callback_map[key]['callback'].__wrapped__(editing, 'nl', 0)
    assert 'Opslag' not in [trace.name for trace in fig.data]
    assert run_callback(app, 'wood-chart.figure', 5, 'nl', 0, editing, 'dashboard',
                        trigger='graph-update.n_intervals') is callbacks.no_update


def test_click_zone_in_wood_diagram_opens_editor():
    """Klik op een zone in het houtdiagram: die zone gaat open in de editor (zonder keuzelijst)."""
    import callbacks
    import zones
    from dash import Dash
    setup_alerts([])
    assert settings.save({'show_wood': ['on']}) == {}
    assert zones.save([{'scope': 0, 'name': 'Opslag', 'color': 'blue', 'mode': 'none', 'level': 'alarm',
                        'temp_min': 10, 'temp_max': 20, 'rh_min': 50, 'rh_max': 70, 'enabled': 'true'}]) == {}
    zone_id = zones.load()[0]['id']
    app = Dash(__name__)
    callbacks.register_callbacks(app)
    fig = run_callback(app, 'wood-chart.figure', 0, 'nl', 0, None, 'dashboard', trigger='selected-language.data')
    curve = next(i for i, trace in enumerate(fig.data) if trace.name == 'Opslag')
    assert fig.data[curve].hoveron == 'fills'                                   # klikbaar op het vlak zelf
    figure = fig.to_plotly_json()
    assert run_callback(app, 'zone-edit-select.value@', {'points': [{'curveNumber': curve}]}, figure,
                        trigger='wood-chart.clickData') == zone_id
    assert run_callback(app, 'zone-edit-select.value@', {'points': [{'curveNumber': len(fig.data) - 1}]}, figure,
                        trigger='wood-chart.clickData') is callbacks.no_update   # sensorpunt: geen zone


def test_zone_editor_script_is_wired():
    """De sleep-editor (assets/zone_editor.js) is de clientside callback zones.edit en levert de punten aan Dash.

    Het slepen zelf (hoeken, middenbollen, dubbelklik) wordt in de browser getest.
    """
    import callbacks
    from dash import Dash
    script = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'assets', 'zone_editor.js'),
                  encoding='utf-8').read()
    for needle in ('zones:', 'edit: function', "set_props('zone-edit-points'", 'zone-editor-mid', 'zone-editor-corner',
                   'dblclick', 'pointerdown', 'plotly_afterplot'):
        assert needle in script, needle
    app = Dash(__name__)
    callbacks.register_callbacks(app)
    assert 'zone-editor-ready.data' in app.callback_map


def test_zone_alarm_has_margin_at_the_edge():
    """Herstel pas als de sensor de hysterese (0.5 °C / 2 % RV) van de rand af is: geen klapperen op de grens."""
    import zones
    names = setup_alerts([])
    assert settings.save({'alert_delay_seconds': 0, 'alert_hysteresis_temp': 0.5, 'alert_hysteresis_humidity': 2}) == {}
    assert zones.save([
        {'scope': 0, 'name': 'Comfort', 'color': 'green', 'mode': 'keep_inside', 'level': 'alarm',
         'temp_min': 18, 'temp_max': 24, 'rh_min': 40, 'rh_max': 60, 'enabled': 'true'},
        {'scope': 0, 'name': 'Schimmel', 'color': 'red', 'mode': 'keep_outside', 'level': 'alarm',
         'temp_min': 0, 'temp_max': 40, 'rh_min': 80, 'rh_max': 100, 'enabled': 'true'}]) == {}
    cel = names['Koelcel']
    alerts.evaluate(cel, {'temperature': 20.0, 'humidity': 61.0}, now=1)       # Comfort verlaten
    assert len(outbox_texts()) == 1
    alerts.evaluate(cel, {'temperature': 20.0, 'humidity': 59.5}, now=2)       # net binnen: nog geen herstel
    assert outbox_texts() == []
    alerts.evaluate(cel, {'temperature': 20.0, 'humidity': 57.0}, now=3)       # 3 % binnen de rand: hersteld
    assert len(outbox_texts()) == 1
    kas = names['Kas']
    alerts.evaluate(kas, {'temperature': 20.0, 'humidity': 81.0}, now=5)        # Schimmel binnen (en Comfort uit)
    outbox_texts()
    alerts.evaluate(kas, {'temperature': 20.0, 'humidity': 79.0}, now=6)        # net buiten Schimmel: nog alarm
    assert not any('Schimmel' in x for x in outbox_texts())
    alerts.evaluate(kas, {'temperature': 20.0, 'humidity': 77.0}, now=7)
    assert any('Schimmel' in x for x in outbox_texts())


def test_zone_alarm_does_not_stick_after_zones_are_saved_again():
    """Opslaan geeft zones nieuwe id's (bv. na tekenen): een alarm op een oude zone mag niet blijven hangen."""
    import zones
    names = setup_alerts([])
    assert settings.save({'alert_delay_seconds': 0}) == {}
    danger = {'scope': 0, 'name': 'Schimmel', 'color': 'red', 'mode': 'keep_outside', 'level': 'alarm',
              'temp_min': 10, 'temp_max': 30, 'rh_min': 80, 'rh_max': 100, 'enabled': 'true'}
    assert zones.save([danger]) == {}
    cel = names['Koelcel']
    alerts.evaluate(cel, {'temperature': 20.0, 'humidity': 85.0}, now=1)
    assert alerts.device_status(cel['id'])[0] == 'alarm'
    assert zones.save([{**danger, 'mode': 'none'}]) == {}                       # nieuwe id, geen alarm meer
    alerts.evaluate(cel, {'temperature': 20.0, 'humidity': 85.0}, now=2)
    assert alerts.device_status(cel['id']) == ('ok', {})


def test_muted_alarm_is_listed_but_sends_nothing():
    names = setup_alerts([{'scope': 0, 'metric': 'temperature', 'max_value': 8, 'enabled': 'true'}])
    assert settings.save({'alert_delay_seconds': 0}) == {}
    cel = names['Koelcel']
    alerts.evaluate(cel, {'temperature': 9.0}, now=1000)
    assert len(outbox_texts()) == 1
    active = alerts.active_alarms(now=1000)
    assert [(a['device'], a['metric'], a['level'], a['phase'], a['since'], a['muted_until']) for a in active] == \
        [('Koelcel', 'temperature', 'alarm', 'alarm', 1000, None)]
    alerts.mute(cel['id'], 'temperature', 3600, now=1000)
    alerts.evaluate(cel, {'temperature': 5.0}, now=1100)              # herstel tijdens dempen: geen melding
    alerts.evaluate(cel, {'temperature': 9.0}, now=1200)              # nieuw alarm tijdens dempen: geen melding
    assert outbox_texts() == []
    assert alerts.active_alarms(now=1200)[0]['muted_until'] == 4600
    alerts.evaluate(cel, {'temperature': 5.0}, now=4700)              # demping voorbij: herstel wordt weer gemeld
    assert len(outbox_texts()) == 1
    alerts.evaluate(cel, {'temperature': 9.0}, now=4800)
    alerts.mute(cel['id'], 'temperature', 3600, now=4800)
    alerts.unmute(cel['id'], 'temperature')
    alerts.evaluate(cel, {'temperature': 5.0}, now=4900)
    assert len(outbox_texts()) == 2


def test_alarm_window_lists_alarms_and_mutes_when_logged_in():
    import json
    import callbacks
    import layout
    from dash import Dash
    names = setup_alerts([{'scope': 0, 'metric': 'temperature', 'max_value': 8, 'enabled': 'true'}])
    alerts._mutes.clear()
    assert settings.save({'alert_delay_seconds': 0}) == {}
    cel = names['Koelcel']
    alerts.evaluate(cel, {'temperature': 9.0})
    assert 'alarm-modal' in str(layout.create_layout())
    app = Dash(__name__)
    callbacks.register_callbacks(app)
    assert run_callback(app, 'alarm-modal.style', 1, 0, trigger='status-summary.n_clicks') == {}
    assert run_callback(app, 'alarm-modal.style', 1, 1, trigger='close-alarm-modal.n_clicks') == {'display': 'none'}
    mute = json.dumps({'device': cel['id'], 'metric': 'temperature', 'minutes': 60, 'type': 'mute'},
                      separators=(',', ':')) + '.n_clicks'
    with app.server.test_request_context():
        listing = str(run_callback(app, 'alarm-list.children', 0, [1], 'nl', {}, trigger=mute, value=1))
        assert 'Koelcel' in listing and not alerts.is_muted(cel['id'], 'temperature')   # dashboard kan publiek zijn
        assert TRANSLATIONS_NL['mute_login'] in listing
        original, auth.is_logged_in = auth.is_logged_in, lambda: True
        try:
            listing = str(run_callback(app, 'alarm-list.children', 0, [1], 'nl', {}, trigger=mute, value=1))
        finally:
            auth.is_logged_in = original
    assert alerts.is_muted(cel['id'], 'temperature') and TRANSLATIONS_NL['muted_until'].split('{')[0] in listing


def test_theme_follows_browser_choice_before_setting():
    """Schakelaar in de kopbalk: keuze per browser (cookie); zonder keuze de standaard uit Settings."""
    import callbacks
    from flask import Flask
    fresh_settings()
    assert settings.save({'dashboard_theme': 'dark'}) == {}
    server = Flask(__name__)
    with server.test_request_context(headers={'Cookie': 'theme=light'}):
        assert callbacks.theme_mode() == 'light'
    with server.test_request_context(headers={'Cookie': 'theme=paars'}):
        assert callbacks.theme_mode() == 'dark'
    with server.test_request_context():
        assert callbacks.theme_mode() == 'dark'
    assert callbacks.theme_mode() == 'dark'                                     # buiten een request (threads)


def test_theme_toggle_in_header_remembers_choice():
    import callbacks
    import layout
    from dash import Dash
    from dash._callback_context import context_value
    fresh_settings()
    app = Dash(__name__)
    callbacks.register_callbacks(app)
    with app.server.test_request_context(headers={'Cookie': 'theme=light'}):
        root = layout.create_layout()
        toggle = next(c for c in components(root) if getattr(c, 'id', None) == 'theme-toggle')
        assert root.className == 'theme-light' and toggle.value == 'light'
    css_class, applied = run_callback(app, 'theme-applied.data', 'dark', trigger='theme-toggle.value')
    assert css_class == 'theme-dark' and applied == 'dark'
    assert 'theme=dark' in context_value.get().dash_response.headers.get('Set-Cookie')


def test_logo_in_header_and_as_favicon():
    import layout
    fresh_settings()
    assert os.path.exists(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'assets', 'logo.svg'))
    root = layout.create_layout()
    assert any(getattr(c, 'src', None) == '/assets/logo.svg' for c in components(root))
    assert 'rel="icon"' in layout.HTML_TEMPLATE and '/assets/logo.svg' in layout.HTML_TEMPLATE


def test_saving_settings_does_not_repeat_active_alarms():
    """Opslaan zonder wijziging aan een regel of zone: actief alarm blijft, geen nieuwe melding."""
    import settings_ui
    import zones
    rule = {'scope': 0, 'metric': 'temperature', 'max_value': 8, 'enabled': 'true'}
    names = setup_alerts([rule])
    assert settings.save({'alert_delay_seconds': 0}) == {}
    assert zones.save([{'scope': 0, 'name': 'Schimmel', 'color': 'red', 'mode': 'keep_outside', 'level': 'alarm',
                        'temp_min': 0, 'temp_max': 40, 'rh_min': 80, 'rh_max': 100, 'enabled': 'true'}]) == {}
    cel = names['Koelcel']
    alerts.evaluate(cel, {'temperature': 9.0, 'humidity': 85.0}, now=1)
    assert len(outbox_texts()) == 2
    assert alerts.save_rules([rule]) == {}                                          # zelfde regel
    assert zones.save(settings_ui.table_rows('zones')) == {}                        # zelfde zone (zelfde id)
    alerts.evaluate(cel, {'temperature': 9.0, 'humidity': 85.0}, now=2)
    assert outbox_texts() == [] and alerts.device_status(cel['id'])[0] == 'alarm'
    assert alerts.save_rules([{**rule, 'max_value': 8.5}]) == {}                    # grens gewijzigd: opnieuw beoordelen
    alerts.evaluate(cel, {'temperature': 9.0, 'humidity': 85.0}, now=3)
    assert any('maximum van 8.5' in x for x in outbox_texts())


def test_board_shows_zone_alarm():
    import json
    import callbacks
    import plotly
    import zones
    from dash import Dash
    names = setup_alerts([])
    database.init_database()
    conn = sqlite3.connect(settings.DB_FILE)
    conn.execute(f'INSERT INTO {database.get_table_name()} (timestamp, temperature, humidity, device_id) VALUES (?, 20, 85, ?)',
                 (int(time.time()), names['Koelcel']['id']))
    conn.commit()
    conn.close()
    assert settings.save({'alert_delay_seconds': 0}) == {}
    assert zones.save([{'scope': 0, 'name': 'Schimmel', 'color': 'red', 'mode': 'keep_outside', 'level': 'alarm',
                        'temp_min': 10, 'temp_max': 30, 'rh_min': 80, 'rh_max': 100, 'enabled': 'true'}]) == {}
    alerts.evaluate(names['Koelcel'], {'temperature': 20.0, 'humidity': 85.0})
    app = Dash(__name__)
    callbacks.register_callbacks(app)
    board, _ = run_callback(app, 'device-overview.children', 0, 'nl', 'board', 'dashboard', trigger='view-toggle.value')
    assert 'Alarm · Zone' in json.dumps(board, cls=plotly.utils.PlotlyJSONEncoder, ensure_ascii=False)


def test_tab_and_url_stay_in_sync():
    """Terug naar het dashboard haalt ?tab=settings uit de adresbalk; F5 op settings blijft op settings."""
    import dash
    import settings_ui
    fresh_settings()
    app = dash.Dash(__name__, suppress_callback_exceptions=True)
    settings_ui.register_settings_callbacks(app)
    assert run_callback(app, 'main-tabs.value', '?tab=settings', 'dashboard', trigger='url.search') == \
        ('settings', dash.no_update)
    assert run_callback(app, 'main-tabs.value', '?tab=settings', 'dashboard', trigger='main-tabs.value') == \
        (dash.no_update, '')
    assert run_callback(app, 'main-tabs.value', '', 'settings', trigger='main-tabs.value') == \
        (dash.no_update, '?tab=settings')


# --- meldingen -----------------------------------------------------------------

TOKEN = '123456:FAKE-test-token-not-a-real-bot-xxxxx'   # nep, alleen formaat


def outbox_texts():
    texts = []
    while not alerts._outbox.empty():
        texts.append(alerts._outbox.get_nowait()['text'])
    return texts


def setup_alerts(rules):
    fresh_settings()
    devices.save_config([bus()], [device('Koelcel'), device('Kas', slave_id=2)])
    assert settings.save({'telegram_enabled': True, 'telegram_bot_token': TOKEN, 'telegram_chat_id': '-1001234',
                          'alert_delay_seconds': 60, 'default_language': 'nl'}) == {}
    assert alerts.save_rules(rules) == {}
    return {d['name']: d for d in devices.load_config()[1]}


def test_notification_settings_secrets_and_required_fields():
    fresh_settings()
    assert settings.save({'telegram_enabled': True}) == {'telegram_bot_token': 'err_required', 'telegram_chat_id': 'err_required'}
    assert settings.save({'telegram_bot_token': 'geen-token'}) == {'telegram_bot_token': 'err_telegram_token'}
    assert settings.save({'smtp_to': 'a@b.nl, fout'}) == {'smtp_to': 'err_email'}
    assert settings.save({'telegram_enabled': True, 'telegram_bot_token': TOKEN, 'telegram_chat_id': '@mijnkanaal'}) == {}
    assert settings.public_values()['telegram_bot_token'] is True          # alleen "ingesteld", nooit de waarde
    assert settings.save({'telegram_bot_token': ''}) == {}                  # leeg = houden
    assert settings.get('telegram_bot_token') == TOKEN
    assert settings.merged({'telegram_bot_token': '', 'telegram_chat_id': '42'})['telegram_bot_token'] == TOKEN


def test_stored_smtp_password_never_goes_to_another_server():
    fresh_settings()
    assert settings.save({'smtp_host': 'mail.example.com', 'smtp_username': 'user', 'smtp_password': 'Geheim!pw'}) == {}
    # Testknop met gewijzigde server en leeg wachtwoord: opgeslagen wachtwoord wordt niet gebruikt
    assert settings.merged({'smtp_host': 'evil.example', 'smtp_password': ''})['smtp_password'] == ''
    assert settings.merged({'smtp_username': 'ander', 'smtp_password': ''})['smtp_password'] == ''
    assert settings.merged({'smtp_security': 'none', 'smtp_password': ''})['smtp_password'] == ''   # geen downgrade
    assert settings.save({'smtp_security': 'none', 'smtp_password': ''}) == {'smtp_password': 'err_secret_reenter'}
    assert settings.merged({'smtp_host': 'mail.example.com', 'smtp_password': ''})['smtp_password'] == 'Geheim!pw'
    # Opslaan met gewijzigde server zonder wachtwoord opnieuw in te vullen: geweigerd
    assert settings.save({'smtp_host': 'evil.example', 'smtp_password': ''}) == {'smtp_password': 'err_secret_reenter'}
    assert settings.get('smtp_host') == 'mail.example.com'
    assert settings.save({'smtp_host': 'smtp.example.org', 'smtp_password': 'Nieuw!pw'}) == {}
    assert settings.save({'smtp_port': '587', 'smtp_password': ''}) == {}      # niets aan bestemming gewijzigd


def test_rule_validation_and_override():
    names = setup_alerts([{'scope': 0, 'metric': 'humidity', 'max_value': 70, 'enabled': 'true'}])
    kas = names['Kas']['id']
    assert alerts.validate_rules([{'scope': 0, 'metric': 'humidity'}])[1] == {0: {'min_value': 'err_rule_empty'}}
    assert alerts.validate_rules([{'scope': 0, 'metric': 'humidity', 'min_value': 9, 'max_value': 5}])[1] \
        == {0: {'max_value': 'err_min_max'}}
    assert alerts.validate_rules([{'scope': 99, 'metric': 'humidity', 'max_value': 5}])[1] == {0: {'scope': 'err_choice'}}
    assert alerts.validate_rules([{'scope': 0, 'metric': 'humidity', 'max_value': 5}] * 2)[1] == {1: {'metric': 'err_duplicate'}}
    assert alerts.save_rules([{'scope': 0, 'metric': 'humidity', 'max_value': 70, 'enabled': 'true'},
                              {'scope': kas, 'metric': 'humidity', 'max_value': 90, 'enabled': 'true'}]) == {}
    assert alerts.effective_rules(kas)[('humidity', 'alarm')]['max_value'] == 90
    assert alerts.effective_rules(names['Koelcel']['id'])[('humidity', 'alarm')]['max_value'] == 70


def test_alarm_delay_single_alert_and_recovery():
    names = setup_alerts([{'scope': 0, 'metric': 'temperature', 'max_value': 8, 'enabled': 'true'}])
    cel = names['Koelcel']
    alerts.evaluate(cel, {'temperature': 9.0}, now=1000)
    alerts.evaluate(cel, {'temperature': 7.0}, now=1030)     # kort boven grens: geen melding
    alerts.evaluate(cel, {'temperature': 9.0}, now=1040)
    alerts.evaluate(cel, {'temperature': 9.5}, now=1080)     # nog geen 60 s
    assert outbox_texts() == []
    alerts.evaluate(cel, {'temperature': 9.6}, now=1100)     # 60 s aanhoudend: alarm
    alerts.evaluate(cel, {'temperature': 10.0}, now=1200)    # geen herhaling
    alerts.evaluate(cel, {'temperature': 7.8}, now=1300)     # binnen grens maar niet voorbij hysterese (0.5)
    texts = outbox_texts()
    assert len(texts) == 1 and 'Koelcel' in texts[0] and '9.6' in texts[0] and 'maximum van 8.0' in texts[0]
    alerts.evaluate(cel, {'temperature': 7.4}, now=1400)     # hersteld
    texts = outbox_texts()
    assert len(texts) == 1 and 'weer normaal' in texts[0]


def test_recovery_message_can_be_disabled_and_low_limit():
    names = setup_alerts([{'scope': 0, 'metric': 'humidity', 'min_value': 30, 'enabled': 'true'}])
    settings.save({'alert_notify_recovery': [], 'alert_delay_seconds': 0})
    kas = names['Kas']
    alerts.evaluate(kas, {'humidity': 25.0}, now=1)
    assert 'minimum van 30.0' in outbox_texts()[0]
    alerts.evaluate(kas, {'humidity': 40.0}, now=2)
    assert outbox_texts() == []


def test_offline_and_online_messages():
    names = setup_alerts([])
    settings.save({'alert_offline_minutes': 5})
    cel = names['Koelcel']
    devices.report_ok(cel['id'], 5.0, 80.0)
    devices.report_ok(names['Kas']['id'], 20.0, 60.0)
    devices._status[cel['id']]['ok_at'] = time.time() - 6 * 60
    alerts.check_offline()
    alerts.check_offline()                                   # niet dubbel
    texts = outbox_texts()
    assert len(texts) == 1 and 'Koelcel' in texts[0] and 'geen meetwaarden' in texts[0]
    alerts.evaluate(cel, {'temperature': 5.0})
    assert 'weer online' in outbox_texts()[0]


def test_new_sensor_without_readings_gets_full_offline_period():
    names = setup_alerts([])
    settings.save({'alert_offline_minutes': 5})
    alerts._first_seen.clear()
    alerts._mutes.clear()
    alerts.check_offline(now=10_000)                         # net toegevoegd, nog geen meting
    alerts.check_offline(now=10_000 + 4 * 60)
    assert outbox_texts() == []
    alerts.check_offline(now=10_000 + 5 * 60)
    assert sorted(t.split(':')[0][2:] for t in outbox_texts()) == sorted(names)


def test_send_channels_hide_secrets():
    fresh_settings()
    config = settings.merged({'telegram_bot_token': TOKEN, 'telegram_chat_id': '42', 'smtp_host': 'mail.example.com',
                              'smtp_from': 'a@example.com', 'smtp_to': 'b@example.com, c@example.com',
                              'smtp_username': 'user', 'smtp_password': 'Geheim!pw'})
    original_post, original_smtp = alerts.requests.post, alerts.smtplib.SMTP
    sent = {}

    def failing_post(url, **kwargs):
        raise alerts.requests.ConnectionError(f'Max retries exceeded with url: {url}')

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            sent['server'] = (host, port)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def starttls(self, context):
            sent['tls'] = True

        def login(self, user, password):
            raise alerts.smtplib.SMTPAuthenticationError(535, f'bad credentials for {user}/{password}')

    try:
        alerts.requests.post, alerts.smtplib.SMTP = failing_post, FakeSMTP
        error = alerts.send_now('telegram', 'x', config)
        assert TOKEN not in error and '***' in error
        error = alerts.send_now('email', 'x', config)
        assert 'Geheim!pw' not in error and sent == {'server': ('mail.example.com', 587), 'tls': True}
    finally:
        alerts.requests.post, alerts.smtplib.SMTP = original_post, original_smtp


def test_notifier_retries_failed_messages():
    setup_alerts([])
    notifier = alerts.Notifier()
    original = alerts.CHANNELS['telegram']
    try:
        alerts.CHANNELS['telegram'] = lambda text, config: (_ for _ in ()).throw(RuntimeError('Bad Gateway'))
        notifier.deliver({'channel': 'telegram', 'text': 'hallo', 'attempt': 0, 'next_try': 0})
        assert alerts.log[0]['ok'] is False and alerts.log[0]['error'] == 'Bad Gateway'
        assert len(notifier.waiting) == 1 and notifier.waiting[0]['next_try'] > time.time()
        alerts.CHANNELS['telegram'] = lambda text, config: None
        notifier.deliver(notifier.waiting.pop())
        assert alerts.log[0]['ok'] is True and alerts.log[0]['attempt'] == 2
    finally:
        alerts.CHANNELS['telegram'] = original


# --- MQTT ----------------------------------------------------------------------

def test_mqtt_settings_validation():
    fresh_settings()
    assert settings.save({'mqtt_enabled': True}) == {'mqtt_host': 'err_required'}
    assert settings.save({'mqtt_topic_prefix': 'fabriek/#'}) == {'mqtt_topic_prefix': 'err_topic'}
    assert settings.save({'mqtt_topic_prefix': '/fabriek'}) == {'mqtt_topic_prefix': 'err_topic'}
    assert settings.save({'mqtt_client_id': 'met spatie'}) == {'mqtt_client_id': 'err_client_id'}
    assert settings.save({'mqtt_enabled': True, 'mqtt_host': 'broker.local', 'mqtt_topic_prefix': 'fabriek/hal1',
                          'mqtt_username': 'edge', 'mqtt_password': 'Mq!pw'}) == {}
    assert settings.save({'mqtt_tls': [], 'mqtt_host': 'evil.example', 'mqtt_password': ''}) == {'mqtt_password': 'err_secret_reenter'}
    assert settings.merged({'mqtt_host': 'evil.example', 'mqtt_password': ''})['mqtt_password'] == ''


def test_mqtt_slugs_are_unique_topic_levels():
    assert mqtt_publisher.slug('Kas noord') == 'kas-noord'
    assert mqtt_publisher.slug('Koelcel #2 (Hal Ü)') == 'koelcel-2-hal-u'
    assert mqtt_publisher.slug('###') == 'sensor'
    names = mqtt_publisher.topic_names({1: {'name': 'Kas 1'}, 5: {'name': 'Kas-1'}, 3: {'name': 'Hal'}})
    assert names == {1: 'kas-1', 3: 'hal', 5: 'kas-1-5'}


class FakeMqttClient:
    def __init__(self):
        self.messages = []

    def publish(self, topic, payload, qos=0, retain=False):
        self.messages.append((topic, payload, qos, retain))


def test_mqtt_publishes_only_new_measurements():
    import json
    fresh_settings()
    mqtt_publisher._latest.clear()
    publisher = mqtt_publisher.Publisher()
    publisher.client = FakeMqttClient()
    config = {'mqtt_topic_prefix': 'fabriek/hal1', 'mqtt_qos': 1, 'mqtt_retain': True}
    devices.save_config([bus()], [device('Kas noord')])
    kas_id = devices.load_config()[1][0]['id']
    mqtt_publisher.store({'id': kas_id, 'name': 'Kas noord'}, {'temperature': 18.666, 'humidity': 62.0, 'dewpoint': 11.1,
                                                               'absolute_humidity': 9.9}, ts=1791972000)
    publisher.publish(config)
    topics = {m[0]: m for m in publisher.client.messages}
    state = json.loads(topics['fabriek/hal1/kas-noord/state'][1])
    assert state['device_id'] == kas_id and state['name'] == 'Kas noord' and state['temperature'] == 18.67
    assert state['timestamp'].startswith('2026-10-')
    assert topics['fabriek/hal1/kas-noord/humidity'][1:] == ('62.0', 1, True)
    assert len(publisher.client.messages) == 5
    publisher.client.messages.clear()
    publisher.publish(config)                                # geen nieuwe meting: niets opnieuw
    assert publisher.client.messages == []


def test_mqtt_home_assistant_discovery():
    import json
    fresh_settings()
    assert settings.save({'mqtt_ha_discovery': True}) == {}
    mqtt_publisher._latest.clear()
    devices.save_config([bus()], [device('Kas noord')])
    kas_id = devices.load_config()[1][0]['id']
    values = {'temperature': 18.0, 'humidity': 62.0, 'dewpoint': 11.1, 'absolute_humidity': 9.9, 'wood_emc': 12.0}
    mqtt_publisher.store({'id': kas_id, 'name': 'Kas noord'}, values)
    publisher = mqtt_publisher.Publisher()
    publisher.client = FakeMqttClient()
    config = {'mqtt_topic_prefix': 'fabriek/hal1', 'mqtt_qos': 0, 'mqtt_retain': False}
    publisher.publish(config)
    topics = {m[0]: m for m in publisher.client.messages}
    base = f'homeassistant/sensor/fabriek-hal1-{kas_id}'
    assert sorted(t for t in topics if t.startswith('homeassistant/')) == sorted(f'{base}/{m}/config' for m in values)
    temp = json.loads(topics[f'{base}/temperature/config'][1])
    assert topics[f'{base}/temperature/config'][3] is True                     # config altijd retained
    assert temp['device']['name'] == 'Kas noord' and temp['device']['manufacturer'] == 'BRDC'
    assert temp['device']['identifiers'] == [f'fabriek-hal1-{kas_id}']
    assert temp['unique_id'] == f'fabriek-hal1-{kas_id}-temperature'
    assert temp['state_topic'] == 'fabriek/hal1/kas-noord/state'
    assert temp['value_template'] == '{{ value_json.temperature }}'
    assert temp['availability_topic'] == 'fabriek/hal1/status'
    assert (temp['device_class'], temp['unit_of_measurement'], temp['state_class']) == ('temperature', '°C', 'measurement')
    assert json.loads(topics[f'{base}/humidity/config'][1])['device_class'] == 'humidity'

    publisher.client.messages.clear()                        # ongewijzigd: geen nieuwe config
    mqtt_publisher.store({'id': kas_id, 'name': 'Kas noord'}, values)
    publisher.publish(config)
    assert not [m for m in publisher.client.messages if m[0].startswith('homeassistant/')]

    publisher.client.messages.clear()                        # houtvocht uit: die entity verdwijnt
    mqtt_publisher.store({'id': kas_id, 'name': 'Kas noord'}, {'temperature': 18.0, 'humidity': 62.0})
    publisher.publish(config)
    removed = {m[0] for m in publisher.client.messages if m[1] == ''}
    assert removed == {f'{base}/{m}/config' for m in ('dewpoint', 'absolute_humidity', 'wood_emc')}

    publisher.client.messages.clear()                        # discovery uit: alles weg
    settings.save({'mqtt_ha_discovery': False})
    publisher.publish(config)
    assert {m[0] for m in publisher.client.messages if m[1] == ''} == \
        {f'{base}/temperature/config', f'{base}/humidity/config'}


def test_mqtt_forgets_deleted_sensors():
    fresh_settings()
    mqtt_publisher._latest.clear()
    devices.save_config([bus()], [device('Kas noord')])
    old_id = devices.load_config()[1][0]['id']
    mqtt_publisher.store({'id': old_id, 'name': 'Kas noord'}, {'temperature': 18.0})
    devices.save_config([bus()], [device('Kas noord')])      # verwijderd en opnieuw toegevoegd: nieuw id
    new_id = devices.load_config()[1][0]['id']
    mqtt_publisher.store({'id': new_id, 'name': 'Kas noord'}, {'temperature': 19.0})
    publisher = mqtt_publisher.Publisher()
    publisher.client = FakeMqttClient()
    publisher.publish({'mqtt_topic_prefix': 'p', 'mqtt_qos': 0, 'mqtt_retain': False})
    assert ('p/kas-noord/temperature', '19.0', 0, False) in publisher.client.messages
    assert old_id not in mqtt_publisher._latest


def test_mqtt_test_connection_reports_errors():
    import socket
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]                         # poort die zeker dicht is
    config = {k: settings.SCHEMA[k]['default'] for k in mqtt_publisher.CONFIG_KEYS}
    config.update(mqtt_host='127.0.0.1', mqtt_port=port)
    error = mqtt_publisher.test_connection(config)
    assert error and 'refused' in error.lower()


# --- houtvocht en kalibratie ---------------------------------------------------

def test_wood_emc_matches_wood_handbook():
    import wood
    fresh_settings()
    for temp, rh, expected in ((20, 65, 12.0), (20, 85, 18.0), (20, 90, 20.5)):
        assert abs(float(wood.emc(temp, rh)) - expected) < 0.2, (temp, rh)
    assert settings.save({'wood_emc_offset': -1.5}) == {}
    assert abs(float(wood.value(20, 65)) - 10.5) < 0.2
    line = wood.iso_line(18, [20])                       # RV waarbij het gecorrigeerde houtvocht 18 % is
    assert abs(float(wood.value(20, line[0])) - 18) < 0.05


def test_wood_value_follows_air_slowly_and_starts_from_history():
    import wood
    fresh_settings()
    database.init_database()
    wood._smooth.clear()
    assert settings.save({'wood_response_hours': 24}) == {}
    now = int(time.time())
    conn = sqlite3.connect(settings.DB_FILE)
    conn.executemany(f'INSERT INTO {database.get_table_name()} (timestamp, temperature, humidity, device_id) '
                     'VALUES (?, 20, 65, 1)', [(now - s,) for s in range(1, 600, 60)])
    conn.commit()
    conn.close()
    first = wood.update(1, 20, 90, now=now)              # natte lucht, maar het hout zat op 12 % (geen vals alarm)
    assert abs(first - 12.0) < 0.2
    after_day = wood.update(1, 20, 90, now=now + 86400)  # na één reactietijd ~63 % van de weg naar 20.5 %
    assert 17 < after_day < 18.5 and wood.current(1) == after_day
    settings.save({'wood_response_hours': 0})
    assert abs(wood.update(1, 20, 65, now=now + 86401) - 12.0) < 0.2


def test_calibration_offsets_and_dewpoint():
    fresh_settings()
    q = queue.Queue()
    dev = {**device('Koelcel', offset_temp=-0.5, offset_humidity=3), 'id': 1}
    poller = modbus_reader.BusPoller({**bus(), 'id': 1}, [dev], q)
    poller.poll(FakeInstrument({1: 200, 2: 980}), dev)     # 20.0 °C / 98.0 % -> 19.5 °C / 100 % (begrensd)
    assert q.get_nowait()[1:3] == (19.5, 100.0)
    dew, _ = modbus_reader.derived_values(20.0, 50.0)
    assert abs(dew - 9.3) < 0.1                            # Magnus; de oude vuistregel gaf 10.0
    assert devices.validate_config([bus()], [device(offset_humidity=50)])[2] == \
        {'devices': {0: {'offset_humidity': 'err_range'}}}
    assert devices.save_config([bus()], [device(offset_temp=0.3)]) == {}
    assert devices.load_config()[1][0]['offset_temp'] == 0.3


def test_poller_feeds_wood_moisture_to_alarms_and_optionally_mqtt():
    import wood
    names = setup_alerts([{'scope': 0, 'metric': 'wood_emc', 'max_value': 20, 'enabled': 'true'}])
    assert settings.save({'alert_delay_seconds': 0, 'wood_response_hours': 0, 'show_wood': []}) == {}
    wood._smooth.clear()
    dev = {**devices.load_config()[1][0], 'id': names['Koelcel']['id']}
    poller = modbus_reader.BusPoller({**bus(), 'id': 1}, [dev], queue.Queue())
    poller.poll(FakeInstrument({1: 200, 2: 920}), dev)     # 20 °C / 92 % -> ~21.7 % houtvocht
    assert 'maximum van 20.0' in outbox_texts()[0]
    assert 'wood_emc' not in mqtt_publisher._latest[dev['id']]['values']
    assert settings.save({'show_wood': ['on']}) == {}
    poller.poll(FakeInstrument({1: 200, 2: 920}), dev)
    assert abs(mqtt_publisher._latest[dev['id']]['values']['wood_emc'] - 21.7) < 0.3


def test_wood_ui_follows_setting():
    import callbacks
    import layout
    import settings_ui
    import wood
    fresh_settings()
    t = TRANSLATIONS['nl']
    assert 'wood_emc' not in [o['value'] for o in layout.metric_options(t)]
    assert layout.wood_style() == {'display': 'none'}
    assert settings.save({'show_wood': ['on']}) == {}
    assert 'wood_emc' in [o['value'] for o in layout.metric_options(t)] and layout.wood_style() == {}
    fig = wood.figure([('Kas', 20.0, 85.0, '#2a78d6')], [(None, 18, 'warning'), (None, 20, 'alarm')], t,
                      callbacks.THEMES['dark'])
    names = [trace.name for trace in fig.data]
    assert 'Kas' in names and 'Waarschuwing ≥ 18 %' in names and 'Alarm ≥ 20 %' in names
    assert {'offset_temp', 'offset_humidity'} <= set(settings_ui.DEVICE_COLUMNS) and 'wood' in settings_ui.SECTIONS


def test_wood_graph_and_zones_from_rules():
    import callbacks
    import pandas as pd
    names = setup_alerts([{'scope': 0, 'metric': 'wood_emc', 'max_value': 18, 'level': 'warning', 'enabled': 'true'},
                          {'scope': 0, 'metric': 'humidity', 'max_value': 80, 'enabled': 'true'}])
    kas = names['Kas']['id']
    alerts.save_rules([{'scope': 0, 'metric': 'wood_emc', 'max_value': 18, 'level': 'warning', 'enabled': 'true'},
                       {'scope': kas, 'metric': 'wood_emc', 'max_value': 16, 'level': 'warning', 'enabled': 'true'}])
    assert callbacks.wood_zones(None) == [(None, 18.0, 'warning')]
    assert callbacks.wood_zones(kas) == [(None, 16.0, 'warning')]
    df = pd.DataFrame({'timestamp': [1], 'temperature': [20.0], 'humidity': [65.0], 'device_id': [1]})
    fig = callbacks.metric_figure(df, {1: 'Kas'}, {}, 'wood_emc', TRANSLATIONS['nl'], 'dark')
    assert abs(fig.data[0].y[0] - 12.0) < 0.2


def run_callback(app, output, *args, trigger, value=None):
    """Roep een geregistreerde Dash callback aan alsof 'trigger' net veranderde (naar value)."""
    from dash._callback_context import context_value
    from dash._utils import AttributeDict
    from flask import Response
    context_value.set(AttributeDict(triggered_inputs=[{'prop_id': trigger, 'value': value}], dash_response=Response()))
    key = output if output in app.callback_map else next(k for k in app.callback_map if output in k)
    return app.callback_map[key]['callback'].__wrapped__(*args)


def test_wood_chart_and_board_follow_setting():
    import json
    import callbacks
    import plotly
    from dash import Dash
    names = setup_alerts([{'scope': 0, 'metric': 'wood_emc', 'max_value': 18, 'level': 'warning', 'enabled': 'true'}])
    database.init_database()
    conn = sqlite3.connect(settings.DB_FILE)
    conn.execute(f'INSERT INTO {database.get_table_name()} (timestamp, temperature, humidity, device_id) VALUES (?, 20, 85, ?)',
                 (int(time.time()), names['Koelcel']['id']))
    conn.commit()
    conn.close()
    app = Dash(__name__)
    callbacks.register_callbacks(app)
    assert run_callback(app, 'wood-chart.figure', 0, 'nl', 0, None, 'dashboard', trigger='selected-language.data') is \
        callbacks.no_update                                  # houtvocht staat uit
    assert settings.save({'show_wood': ['on']}) == {}
    fig = run_callback(app, 'wood-chart.figure', 0, 'nl', 0, None, 'dashboard', trigger='selected-language.data')
    assert {'Koelcel', 'Waarschuwing ≥ 18 %'} <= {trace.name for trace in fig.data}
    board, _ = run_callback(app, 'device-overview.children', 0, 'nl', 'board', 'dashboard', trigger='view-toggle.value')
    assert 'Houtvocht' in json.dumps(board, cls=plotly.utils.PlotlyJSONEncoder, ensure_ascii=False)


def test_wood_column_stays_visible_on_phones():
    """Houtvocht is voor wie het aanzet de hoofdwaarde: geen col-wide (die is verborgen op smalle schermen)."""
    import callbacks
    from dash import Dash
    setup_alerts([])
    assert settings.save({'show_wood': ['on']}) == {}
    app = Dash(__name__)
    callbacks.register_callbacks(app)
    board, _ = run_callback(app, 'device-overview.children', 0, 'nl', 'board', 'dashboard', trigger='view-toggle.value')
    head = board.children.children[0].children.children
    wood_head = next(cell for cell in head if cell is not None and TRANSLATIONS_NL['wood_emc'] in str(cell.children))
    assert 'col-wide' not in (wood_head.className or '')


def test_board_has_short_headers_for_phones():
    """Lange woorden als 'Luchtvochtigheid' passen niet op een telefoon: daar korte koppen."""
    import callbacks
    from dash import Dash
    setup_alerts([])
    assert settings.save({'show_wood': ['on']}) == {}
    app = Dash(__name__)
    callbacks.register_callbacks(app)
    board, _ = run_callback(app, 'device-overview.children', 0, 'nl', 'board', 'dashboard', trigger='view-toggle.value')
    head = board.children.children[0].children.children
    shorts = [span.children for cell in head if cell is not None and isinstance(cell.children, list)
              for span in cell.children if getattr(span, 'className', '') == 'th-short']
    assert shorts == [TRANSLATIONS_NL['short_temperature'], TRANSLATIONS_NL['short_humidity'], TRANSLATIONS_NL['short_wood']]


def test_invalid_humidity_is_rejected_not_clamped_to_zero():
    """Alleen de correctie mag worden begrensd; een kapotte ruwe meting blijft een fout (geen stille 0 %)."""
    fresh_settings()
    q = queue.Queue()
    dev = {**device('Koelcel'), 'id': 1}
    poller = modbus_reader.BusPoller({**bus(), 'id': 1}, [dev], q)
    poller.poll(FakeInstrument({1: 188, 2: -50}), dev)      # -5.0 % RV: onmogelijk
    assert q.empty() and 'out of range' in devices.status(1)['error']


def test_rule_hint_explains_levels():
    for lang, texts in TRANSLATIONS.items():
        assert texts['opt_level_warning'].lower() in texts['hint_rules'].lower(), lang


def test_comfort_uses_same_dewpoint_as_measurements():
    import callbacks
    assert callbacks.humidex_score(26, 30) == 4     # Magnus: humidex 26.0; de oude vuistregel gaf 28.3 (score 5)


def test_wood_value_restarts_when_wood_settings_change():
    """Andere correctie of reactietijd: niet dagenlang naar de nieuwe waarde kruipen, maar opnieuw beginnen."""
    import wood
    fresh_settings()
    database.init_database()
    wood._smooth.clear()
    assert settings.save({'wood_response_hours': 24, 'wood_emc_offset': 0}) == {}
    now = int(time.time())
    assert abs(wood.update(1, 20, 65, now=now) - 12.0) < 0.2
    assert settings.save({'wood_emc_offset': -2}) == {}
    assert abs(wood.update(1, 20, 65, now=now + 60) - 10.0) < 0.2


def test_limits_shown_in_time_chart():
    """Grenswaarden van de getoonde grootheid als lijnen in de tijdgrafiek (alleen die grootheid)."""
    import callbacks
    import pandas as pd
    setup_alerts([{'scope': 0, 'metric': 'temperature', 'max_value': 8, 'level': 'alarm', 'enabled': 'true'},
                  {'scope': 0, 'metric': 'temperature', 'min_value': 2, 'max_value': 6, 'level': 'warning',
                   'enabled': 'true'},
                  {'scope': 0, 'metric': 'humidity', 'max_value': 80, 'enabled': 'true'}])
    df = pd.DataFrame({'timestamp': [1, 2], 'temperature': [5.0, 7.0], 'humidity': [60.0, 70.0], 'device_id': [1, 1]})
    limits = callbacks.limit_rules('temperature', None)
    fig = callbacks.metric_figure(df, {1: 'Kas'}, {}, 'temperature', TRANSLATIONS['nl'], 'dark', limits=limits)
    lines = sorted((shape.y0, shape.line.color) for shape in fig.layout.shapes)
    k = callbacks.THEMES['dark']
    assert lines == [(2, k['warn']), (6, k['warn']), (8, k['alarm'])]


def test_warning_and_alarm_levels():
    names = setup_alerts([{'scope': 0, 'metric': 'wood_emc', 'max_value': 18, 'level': 'warning', 'enabled': 'true'},
                          {'scope': 0, 'metric': 'wood_emc', 'max_value': 20, 'level': 'alarm', 'enabled': 'true'}])
    assert settings.save({'alert_delay_seconds': 0, 'alert_hysteresis_wood': 0.5}) == {}
    cel = names['Koelcel']
    alerts.evaluate(cel, {'wood_emc': 18.5}, now=1)
    texts = outbox_texts()
    assert len(texts) == 1 and 'waarschuwingsgrens van 18.0' in texts[0]
    assert alerts.device_status(cel['id']) == ('warn', {'wood_emc': 'pending'})
    alerts.evaluate(cel, {'wood_emc': 20.4}, now=2)
    assert 'maximum van 20.0' in outbox_texts()[0]
    assert alerts.device_status(cel['id']) == ('alarm', {'wood_emc': 'alarm'})
    rule = {'scope': 0, 'metric': 'wood_emc', 'max_value': 18, 'level': 'warning'}
    assert alerts.validate_rules([rule, rule])[1] == {1: {'metric': 'err_duplicate'}}
    assert alerts.validate_rules([{**rule, 'level': 'x'}])[1] == {0: {'level': 'err_choice'}}


# --- vertalingen --------------------------------------------------------------

def test_translations_have_same_placeholders():
    import string
    reference = TRANSLATIONS['nl']
    for lang, texts in TRANSLATIONS.items():
        for key, text in texts.items():
            names = {f[1] for f in string.Formatter().parse(text) if f[1]}
            expected = {f[1] for f in string.Formatter().parse(reference[key]) if f[1]}
            assert names == expected, (lang, key, names, expected)


def test_layout_has_no_untranslated_dutch_text():
    import json
    import layout
    import plotly
    fresh_settings()
    settings.save({'default_language': 'es'})
    rendered = json.dumps(layout.create_layout(), cls=plotly.utils.PlotlyJSONEncoder, ensure_ascii=False)
    for dutch in ('Laatste', 'Selecteer', 'Toepassen', 'Snelle selectie', 'Tijdstip', 'Temperatuur', 'uur', 'Maand'):
        assert dutch not in rendered, dutch
    assert 'Aplicar' in rendered and 'Selección rápida' in rendered


def test_report_wood_levels():
    import report
    assert [report.level(v) for v in (12, 16, 16.1, 18, 18.5, 20, 20.1)] == \
        ['normal', 'normal', 'yellow', 'yellow', 'orange', 'orange', 'red']


def test_report_period_is_previous_month():
    import report
    from zoneinfo import ZoneInfo
    tz = ZoneInfo('Europe/Amsterdam')
    assert report.period('month', datetime(2026, 1, 5, 8, tzinfo=tz)) == \
        (datetime(2025, 12, 1, tzinfo=tz), datetime(2026, 1, 1, tzinfo=tz))


def test_report_period_is_previous_week_from_monday():
    import report
    from zoneinfo import ZoneInfo
    tz = ZoneInfo('Europe/Amsterdam')
    assert report.period('week', datetime(2026, 11, 3, 8, tzinfo=tz)) == \
        (datetime(2026, 10, 26, tzinfo=tz), datetime(2026, 11, 2, tzinfo=tz))


def test_report_current_period_runs_until_now():
    import report
    from zoneinfo import ZoneInfo
    tz = ZoneInfo('Europe/Amsterdam')
    now = datetime(2026, 11, 3, 8, tzinfo=tz)
    assert report.period('month', now, current=True) == (datetime(2026, 11, 1, tzinfo=tz), now)


def _insert_hourly(device_id, start, hours, temp, hum):
    """Eén meting per uur in de juiste dagtabel; temp en hum zijn functies van het uur."""
    conn = sqlite3.connect(settings.DB_FILE)
    for h in range(hours):
        ts = start + h * 3600
        table = database.get_table_name(datetime.fromtimestamp(ts))
        database.ensure_table_exists(conn.cursor(), table)
        conn.execute(f'INSERT INTO {table} (timestamp, temperature, humidity, device_id) VALUES (?, ?, ?, ?)',
                     (ts, temp(h), hum(h), device_id))
    conn.commit()
    conn.close()


def test_report_table_has_min_max_within_the_period():
    import report
    from zoneinfo import ZoneInfo
    fresh_settings()
    database.init_database()
    devices.save_config([bus()], [device('Kas noord')])
    kas = devices.load_config()[1][0]['id']
    tz = ZoneInfo('Europe/Amsterdam')
    start, end = datetime(2026, 10, 1, tzinfo=tz), datetime(2026, 11, 1, tzinfo=tz)
    _insert_hourly(kas, int(start.timestamp()), 744, lambda h: 15 + (h % 24) / 4, lambda h: 60 + h / 31)
    _insert_hourly(kas, int(start.timestamp()) - 3600, 1, lambda h: 99, lambda h: 99)   # buiten de periode
    row = report.collect(start, end)[0]
    assert row['name'] == 'Kas noord'
    assert (row['temp_min'], row['temp_max'], row['hum_min'], row['hum_max']) == (15, 20.75, 60, 60 + 743 / 31)


def test_report_wood_moisture_per_day_and_min_max():
    import report
    import wood
    from zoneinfo import ZoneInfo
    fresh_settings()
    database.init_database()
    settings.save({'wood_response_hours': 0})                          # houtvocht = actuele waarde
    devices.save_config([bus()], [device('Kas noord')])
    kas = devices.load_config()[1][0]['id']
    tz = ZoneInfo('Europe/Amsterdam')
    start, end = datetime(2026, 10, 1, tzinfo=tz), datetime(2026, 11, 1, tzinfo=tz)
    _insert_hourly(kas, int(start.timestamp()), 744, lambda h: 15, lambda h: 60 + h / 31)
    row = report.collect(start, end)[0]
    assert abs(row['wood_min'] - float(wood.value(15, 60))) < 0.01
    assert abs(row['wood_max'] - float(wood.value(15, 60 + 743 / 31))) < 0.01
    days = row['days']
    assert [d.day for d, _ in days] == list(range(1, 32))
    assert days[0][1] < days[-1][1]


def test_report_wood_moisture_follows_the_response_time():
    import report
    import wood
    from zoneinfo import ZoneInfo
    fresh_settings()
    database.init_database()
    settings.save({'wood_response_hours': 24})
    devices.save_config([bus()], [device('Kas noord')])
    kas = devices.load_config()[1][0]['id']
    tz = ZoneInfo('Europe/Amsterdam')
    start, end = datetime(2026, 10, 26, tzinfo=tz), datetime(2026, 11, 2, tzinfo=tz)
    _insert_hourly(kas, int(start.timestamp()), 168, lambda h: 20, lambda h: 95 if h == 100 else 60)
    row = report.collect(start, end)[0]
    assert row['hum_max'] == 95                                         # luchtwaarde wel
    assert row['wood_max'] < float(wood.value(20, 70))                  # één uur piek nauwelijks in het hout


def test_report_pdf_in_spanish():
    import report
    from zoneinfo import ZoneInfo
    fresh_settings()
    database.init_database()
    devices.save_config([bus()], [device('Kas noord'), device('Hal', slave_id=2)])
    kas, hal = (d['id'] for d in devices.load_config()[1])
    tz = ZoneInfo('Europe/Amsterdam')
    start, end = datetime(2026, 10, 1, tzinfo=tz), datetime(2026, 11, 1, tzinfo=tz)
    _insert_hourly(kas, int(start.timestamp()), 744, lambda h: 15, lambda h: 70 + h / 31)
    _insert_hourly(hal, int(start.timestamp()), 744, lambda h: 20, lambda h: 50)
    pdf = report.build_pdf(start, end, 'es')
    assert pdf.startswith(b'%PDF')
    assert b'Informe automatizado estado de humedad' in pdf             # titel in de metadata


def test_report_is_mailed_once_per_period():
    import report
    from zoneinfo import ZoneInfo
    fresh_settings()
    database.init_database()
    assert settings.save({'report_period': 'month', 'report_language': 'es', 'smtp_enabled': True,
                          'smtp_host': 'mail.example.com', 'smtp_from': 'a@example.com', 'smtp_to': 'b@example.com'}) == {}
    tz = ZoneInfo('Europe/Amsterdam')
    sent = []
    original = alerts.send_email
    alerts.send_email = lambda text, config, attachment=None: sent.append((text, attachment))
    try:
        assert not report.check(datetime(2026, 11, 1, 6, 30, tzinfo=tz))           # nog geen 07:00
        assert report.check(datetime(2026, 11, 1, 7, 5, tzinfo=tz))
        assert not report.check(datetime(2026, 11, 2, 9, 0, tzinfo=tz))            # al verstuurd
    finally:
        alerts.send_email = original
    assert len(sent) == 1
    text, (filename, pdf) = sent[0]
    assert text.startswith('Informe de humedad 01-10-2026 – 31-10-2026')
    assert filename == 'informe-2026-10-01.pdf' and pdf.startswith(b'%PDF')


def test_report_failed_mail_is_logged_and_retried_after_an_hour():
    import report
    from zoneinfo import ZoneInfo
    fresh_settings()
    database.init_database()
    settings.save({'report_period': 'week', 'smtp_enabled': True, 'smtp_host': 'mail.example.com',
                   'smtp_from': 'a@example.com', 'smtp_to': 'b@example.com'})
    tz = ZoneInfo('Europe/Amsterdam')
    calls = []

    def failing(text, config, attachment=None):
        calls.append(text)
        raise OSError('connection refused')
    original = alerts.send_email
    alerts.send_email = failing
    alerts.log.clear()
    try:
        assert not report.check(datetime(2026, 11, 2, 7, 0, tzinfo=tz))
        assert not report.check(datetime(2026, 11, 2, 7, 30, tzinfo=tz))           # nog geen uur later
        assert not report.check(datetime(2026, 11, 2, 8, 1, tzinfo=tz))
    finally:
        alerts.send_email = original
    assert len(calls) == 2
    assert alerts.log[0]['ok'] is False and alerts.log[0]['error'] == 'connection refused'


def test_email_can_carry_a_pdf_attachment():
    fresh_settings()
    config = settings.merged({'smtp_host': 'mail.example.com', 'smtp_from': 'a@example.com', 'smtp_to': 'b@example.com',
                              'smtp_security': 'none'})
    sent = []

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def send_message(self, message):
            sent.append(message)

    original = alerts.smtplib.SMTP
    alerts.smtplib.SMTP = FakeSMTP
    try:
        alerts.send_email('Informe\n\ntexto', config, ('informe-2026-10-01.pdf', b'%PDF-1.4 demo'))
    finally:
        alerts.smtplib.SMTP = original
    [attachment] = list(sent[0].iter_attachments())
    assert attachment.get_filename() == 'informe-2026-10-01.pdf'
    assert attachment.get_content_type() == 'application/pdf' and attachment.get_content() == b'%PDF-1.4 demo'


def test_report_download_requires_login():
    import dash
    import base64
    import settings_ui
    fresh_settings()
    database.init_database()
    devices.init_devices()
    settings.save({'report_language': 'es'})
    app = dash.Dash(__name__, suppress_callback_exceptions=True)
    settings_ui.register_settings_callbacks(app)
    download = next(e['callback'].__wrapped__ for e in app.callback_map.values()
                    if getattr(e['callback'], '__wrapped__', None) and e['callback'].__wrapped__.__name__ == 'download_report')
    original_login = auth.is_logged_in
    try:
        with app.server.test_request_context():
            assert download(1, 'last_month', 'nl') is dash.no_update
            auth.is_logged_in = lambda: True
            result = download(1, 'last_month', 'nl')
    finally:
        auth.is_logged_in = original_login
    assert result['filename'].startswith('informe-') and result['filename'].endswith('-01.pdf')
    assert base64.b64decode(result['content']).startswith(b'%PDF')


def test_report_thread_keeps_checking_after_errors():
    import report
    calls = []
    original_check, original_sleep = report.check, report.time.sleep

    def check():
        calls.append(1)
        raise sqlite3.OperationalError('database is locked')

    def sleep(seconds):
        assert seconds == 60
        if len(calls) >= 2:
            raise SystemExit
    report.check, report.time.sleep = check, sleep
    try:
        report._loop()
    except SystemExit:
        pass
    finally:
        report.check, report.time.sleep = original_check, original_sleep
    assert len(calls) == 2


def test_updater_selfcheck():
    """Release kiezen (pre-release regels) en rollback van een backup; zit in updater.py zelf."""
    import subprocess
    here = os.path.dirname(os.path.abspath(__file__))
    done = subprocess.run([sys.executable, 'updater.py'], cwd=here, capture_output=True, text=True)
    assert done.returncode == 0 and done.stdout.strip() == 'ok', done.stderr


def test_update_without_write_access_changes_nothing():
    """Service zonder schrijfrecht: stoppen vóór de eerste wijziging en de reden tonen."""
    import updater
    names = ('APP_DIR', 'STATE_DIR', 'PENDING', 'RESULT', 'BACKUP', '_download')
    saved = {name: getattr(updater, name) for name in names}
    with tempfile.TemporaryDirectory() as app_dir, tempfile.TemporaryDirectory() as release:
        for folder, content in ((app_dir, 'old'), (release, 'new')):
            for name in ('app.py', 'requirements.txt'):
                with open(os.path.join(folder, name), 'w') as f:
                    f.write(content)
        locked = os.path.join(app_dir, 'app.py')
        os.chmod(locked, 0o444)
        state = os.path.join(app_dir, 'src', 'update')
        try:
            updater.APP_DIR, updater.STATE_DIR = app_dir, state
            updater.PENDING, updater.RESULT, updater.BACKUP = (
                os.path.join(state, n) for n in ('pending.json', 'result.json', 'backup.zip'))
            updater._download = lambda url, dest: release
            updater._lock.acquire()
            updater._apply({'zip': '', 'version': '9.9.9'})
            assert 'no write access' in updater.status()['failed']
            assert updater.status()['state'] == 'idle'
            assert not os.path.exists(updater.PENDING)
            with open(locked) as f:
                assert f.read() == 'old'
        finally:
            os.chmod(locked, 0o644)
            for name, value in saved.items():
                setattr(updater, name, value)


def test_update_check_now():
    """Knop 'Nu controleren': nieuwer, actueel, mislukt en git clone."""
    import io
    import json
    import updater
    saved = updater.APP_DIR, updater.urllib.request.urlopen, dict(updater._cache)
    release = [{'tag_name': 'v9.0.0', 'zipball_url': 'z'}]
    with tempfile.TemporaryDirectory() as app_dir:
        with open(os.path.join(app_dir, 'pyproject.toml'), 'w') as f:
            f.write('version = "1.0.0"\n')

        def offline(*args, **kwargs):
            raise OSError('offline')

        try:
            updater.APP_DIR = app_dir
            updater.urllib.request.urlopen = lambda *a, **k: io.BytesIO(json.dumps(release).encode())
            assert updater.check_now() == ('available', '9.0.0')
            release.clear()
            assert updater.check_now() == ('current', '1.0.0')
            updater.urllib.request.urlopen = offline
            assert updater.check_now() == ('failed', 'offline')
            os.mkdir(os.path.join(app_dir, '.git'))
            assert updater.check_now() == ('git', None)
        finally:
            updater.APP_DIR, updater.urllib.request.urlopen = saved[0], saved[1]
            updater._cache.update(saved[2])


if __name__ == '__main__':
    tests = [(name, fn) for name, fn in sorted(globals().items()) if name.startswith('test_') and callable(fn)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"✓ {name}")
        except Exception:
            failed += 1
            print(f"✗ {name}")
            traceback.print_exc()
    print(f"\n{len(tests) - failed}/{len(tests)} tests geslaagd")
    sys.exit(1 if failed else 0)
