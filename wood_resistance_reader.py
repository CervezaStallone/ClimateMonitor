"""Houtvocht via elektrische weerstand (xylohygrometer) inlezen van twee seriële poorten.

- Mux-poort: stuurt het kanaalnummer 0-15 (de mux wisselt zelf, ~elke 5 s, configureerbaar).
- Meter-poort: SCPI-multimeter (Labloot LB1041), weerstand opgevraagd met `MEAS:RES?`.

De twee poorten zijn niet gekoppeld, dus we correleren zelf: bij een kanaalwissel (nieuw nummer op
de mux-poort) wachten we kort (settle), lezen dan de weerstand en kennen die toe aan dat kanaal.
Weerstand -> vochtgehalte via wood_resistance.py (per houtsoort). Alarm boven de drempel (bv. 16 %)
hergebruikt de verzendmachinerie van alerts.py (Telegram/e-mail). Opslag: 1 waarde per kanaal per
wood_res_store_minutes in de eigen dag-tabel.

ponytail: settle-tijd < mux-dwell, anders meet je het vorige kanaal. Knob staat in Settings.
"""
import re
import sqlite3
import threading
import time
from datetime import datetime

import serial

import alerts
import settings
import wood_resistance
from database import DB_FILE, ensure_wood_table, get_wood_table_name

OVERLOAD = 1e9             # LB1041 meldt open circuit / buiten bereik als 1e+09 (= te droog)
RECONNECT_MAX_BACKOFF = 60


def parse_channel(line):
    """Eerste getal 0-15 uit een mux-regel, of None (format-robuust: 'CH7', '7', '07' werken allemaal)."""
    match = re.search(r'\d+', line)
    if match:
        channel = int(match.group())
        if 0 <= channel <= 15:
            return channel
    return None


def parse_resistance(response):
    """SCPI-antwoord -> weerstand in ohm, None bij overload/ongeldig (zoals het voorbeeldscript)."""
    try:
        resistance = float(response)
    except ValueError:
        return None
    return None if resistance >= OVERLOAD else resistance


class ThresholdAlarm:
    """Per kanaal: alarm bij vocht > drempel na 'delay' s aanhoudend; herstel onder drempel - hysterese.

    Overload (mc None) herstelt NIET automatisch een lopend alarm: een open circuit kan een losse
    probe zijn, niet per se droog hout. Pas een geldige lage meting heft het alarm op.
    """

    def __init__(self):
        self.state = {}   # channel -> {'phase': 'normal'|'pending'|'alarm', 'since': epoch}

    def evaluate(self, channel, mc, threshold, delay, hysteresis, now):
        state = self.state.setdefault(channel, {'phase': 'normal'})
        breach = mc is not None and mc > threshold
        if state['phase'] == 'alarm':
            if mc is not None and mc <= threshold - hysteresis:
                self.state[channel] = {'phase': 'normal'}
                return 'recovered'
            return None
        if not breach:
            self.state[channel] = {'phase': 'normal'}
            return None
        if state['phase'] != 'pending':
            self.state[channel] = state = {'phase': 'pending', 'since': now}
        if now - state['since'] >= delay:
            self.state[channel] = {'phase': 'alarm', 'since': state['since']}
            return 'alarm'
        return None


def read_meter(meter):
    """Vraag de weerstand op (ohm), None bij overload/geen antwoord."""
    meter.reset_input_buffer()
    meter.write(b'MEAS:RES?\r\n')
    meter.flush()
    response = meter.readline().decode('ascii', errors='replace').strip()
    return parse_resistance(response) if response else None


class Reader(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True, name='wood-resistance-reader')
        self.alarm = ThresholdAlarm()
        self.last_stored = {}   # channel -> epoch van laatste opslag

    def run(self):
        backoff = 1
        while True:
            if not settings.get('wood_res_enabled'):
                time.sleep(5)
                continue
            mux_port, meter_port = settings.get('wood_res_mux_port'), settings.get('wood_res_meter_port')
            if not mux_port or not meter_port:
                time.sleep(5)
                continue
            mux = meter = None
            try:
                mux = serial.Serial(mux_port, settings.get('wood_res_mux_baudrate'), timeout=5)
                meter = serial.Serial(meter_port, settings.get('wood_res_meter_baudrate'), timeout=2)
                print(f"✓ Houtvocht-weerstand verbonden (mux {mux_port}, meter {meter_port})")
                backoff = 1
                self.loop(mux, meter)
            except (serial.SerialException, OSError) as e:
                print(f"✗ Houtvocht-weerstand ({mux_port}/{meter_port}): {e}")
                time.sleep(backoff)
                backoff = min(backoff * 2, RECONNECT_MAX_BACKOFF)
            finally:
                for port in (mux, meter):
                    try:
                        if port is not None:
                            port.close()
                    except Exception:
                        pass

    def loop(self, mux, meter):
        """Lees mux-regels; bij een nieuw kanaal: settle, meet weerstand, verwerk."""
        last_channel = None
        while settings.get('wood_res_enabled'):
            line = mux.readline().decode('ascii', errors='replace').strip()
            if not line:
                continue   # timeout zonder wissel
            channel = parse_channel(line)
            if channel is None or channel == last_channel:
                continue
            last_channel = channel
            time.sleep(settings.get('wood_res_settle_seconds'))
            ohm = read_meter(meter)
            mux.reset_input_buffer()   # oude regels van dit kanaal weg, hervat op de volgende wissel
            self.process(channel, ohm)

    def process(self, channel, ohm):
        now = time.time()
        species = settings.get('wood_res_species')
        threshold = settings.get('wood_res_threshold')
        mc = wood_resistance.moisture_from_resistance(ohm, species) if ohm is not None else None

        result = self.alarm.evaluate(channel, mc, threshold, settings.get('alert_delay_seconds'),
                                     settings.get('alert_hysteresis_wood'), now)
        if result == 'alarm':
            alerts.send(f"⚠️ Wood moisture alarm: channel {channel} at {mc:.1f}% "
                        f"(> {threshold:.0f}%, {species})")
        elif result == 'recovered' and settings.get('alert_notify_recovery'):
            alerts.send(f"✅ Wood moisture recovered: channel {channel} at {mc:.1f}% (< {threshold:.0f}%)")

        if now - self.last_stored.get(channel, 0) >= settings.get('wood_res_store_minutes') * 60:
            self.store(now, channel, ohm, mc, species)
            self.last_stored[channel] = now

        if settings.get('debug_logging'):
            shown = 'overload' if ohm is None else f'{ohm / 1e6:.3f} MΩ'
            print(f"{datetime.now():%H:%M:%S} wood ch{channel}: {shown} -> "
                  f"{'--' if mc is None else f'{mc:.1f}%'}")

    def store(self, now, channel, ohm, mc, species):
        conn = sqlite3.connect(DB_FILE, timeout=30)
        try:
            table = get_wood_table_name(datetime.fromtimestamp(now))
            ensure_wood_table(conn.cursor(), table)
            conn.execute(f'INSERT INTO {table} (timestamp, channel, resistance, wood_mc, species) '
                         'VALUES (?, ?, ?, ?, ?)', (int(now), channel, ohm, mc, species))
            conn.commit()
        except sqlite3.Error as e:
            print(f"Houtvocht-weerstand opslag fout: {e}")
        finally:
            conn.close()


def start():
    """Start de reader-thread (idle zolang wood_res_enabled uit staat, zodat aanzetten geen herstart vraagt)."""
    Reader().start()
    print("✓ Houtvocht-weerstand reader gestart" if settings.get('wood_res_enabled')
          else "Houtvocht-weerstand reader: stand-by (wood_res_enabled = false)")


if __name__ == '__main__':
    assert parse_channel('CH 7') == 7
    assert parse_channel('channel=15') == 15
    assert parse_channel('16') is None          # buiten 0-15
    assert parse_channel('geen getal') is None
    assert parse_resistance('2305000') == 2305000.0
    assert parse_resistance('1e+09') is None    # overload (LB1041)
    assert parse_resistance('0') == 0.0         # glitch-nul: formule geeft None
    assert parse_resistance('x') is None

    a = ThresholdAlarm()
    assert a.evaluate(0, 12.0, 16, 60, 0.5, 1000) is None      # onder drempel
    assert a.evaluate(0, 18.0, 16, 60, 0.5, 1000) is None      # breach, vertraging loopt
    assert a.evaluate(0, 18.0, 16, 60, 0.5, 1030) is None
    assert a.evaluate(0, 18.0, 16, 60, 0.5, 1061) == 'alarm'   # na delay
    assert a.evaluate(0, 18.0, 16, 60, 0.5, 1100) is None      # geen herhaling
    assert a.evaluate(0, 15.4, 16, 60, 0.5, 1200) == 'recovered'   # onder drempel - hysterese
    assert a.evaluate(0, 18.0, 16, 0, 0.5, 1300) == 'alarm'    # delay 0 -> direct

    b = ThresholdAlarm()
    assert b.evaluate(1, 18.0, 16, 0, 0.5, 0) == 'alarm'
    assert b.evaluate(1, None, 16, 0, 0.5, 10) is None         # overload herstelt niet
    assert b.state[1]['phase'] == 'alarm'
    print('ok')
