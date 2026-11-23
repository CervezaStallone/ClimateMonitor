import sqlite3
import os
from datetime import datetime, timedelta

import settings
from settings import DB_FILE


def get_table_name(date=None):
    """Genereer tabel naam voor specifieke datum (table-per-day partitioning)"""
    if date is None:
        date = datetime.now()
    return f"measurements_{date.strftime('%Y%m%d')}"


def ensure_table_exists(cursor, table_name):
    """Maak tabel aan als deze nog niet bestaat"""
    cursor.execute(f'''
        CREATE TABLE IF NOT EXISTS {table_name} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp INTEGER NOT NULL,
            temperature REAL NOT NULL,
            humidity REAL NOT NULL,
            dewpoint REAL,
            absolute_humidity REAL,
            device_id INTEGER NOT NULL DEFAULT 1
        )
    ''')
    cursor.execute(f'CREATE INDEX IF NOT EXISTS idx_{table_name}_timestamp ON {table_name}(timestamp)')
    cursor.execute(f'CREATE INDEX IF NOT EXISTS idx_{table_name}_device ON {table_name}(device_id, timestamp)')


def migrate_device_column(cursor):
    """Upgrade van oudere versies: device_id kolom toevoegen (bestaande metingen = device 1).

    ALTER TABLE ADD COLUMN met DEFAULT herschrijft geen bestaande rijen, dus ook snel bij grote databases.
    """
    for table_name in get_all_measurement_tables(cursor):
        columns = [row[1] for row in cursor.execute(f'PRAGMA table_info({table_name})')]
        if 'device_id' not in columns:
            cursor.execute(f'ALTER TABLE {table_name} ADD COLUMN device_id INTEGER NOT NULL DEFAULT 1')
            cursor.execute(f'CREATE INDEX IF NOT EXISTS idx_{table_name}_device ON {table_name}(device_id, timestamp)')


def get_all_measurement_tables(cursor):
    """Haal alle measurements tabellen op (gesorteerd op datum)"""
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'measurements_%' ORDER BY name")
    return [row[0] for row in cursor.fetchall()]


# Houtvocht via weerstand: eigen dag-tabellen (ander schema dan measurements: geen temp/rh, wel kanaal + soort).
WOOD_TABLE_PREFIX = 'wood_resistance_'


def get_wood_table_name(date=None):
    if date is None:
        date = datetime.now()
    return f"{WOOD_TABLE_PREFIX}{date.strftime('%Y%m%d')}"


def ensure_wood_table(cursor, table_name):
    """resistance/wood_mc mogen NULL zijn (overload = te droog / open circuit)."""
    cursor.execute(f'''
        CREATE TABLE IF NOT EXISTS {table_name} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp INTEGER NOT NULL,
            channel INTEGER NOT NULL,
            resistance REAL,
            wood_mc REAL,
            species TEXT NOT NULL
        )
    ''')
    cursor.execute(f'CREATE INDEX IF NOT EXISTS idx_{table_name}_ch ON {table_name}(channel, timestamp)')


def get_tables_for_timerange(cursor, start_timestamp=None, end_timestamp=None):
    """Bepaal welke tabellen relevant zijn voor een tijdsbereik"""
    all_tables = get_all_measurement_tables(cursor)
    
    if start_timestamp is None and end_timestamp is None:
        return all_tables
    
    relevant_tables = []
    for table_name in all_tables:
        try:
            date_str = table_name.replace('measurements_', '')
            table_date = datetime.strptime(date_str, '%Y%m%d')
            table_start = int(table_date.timestamp())
            table_end = int((table_date + timedelta(days=1)).timestamp())
            
            # Check of tabel overlapt met gevraagde tijdsbereik
            if start_timestamp and table_end < start_timestamp:
                continue
            if end_timestamp and table_start > end_timestamp:
                continue
            
            relevant_tables.append(table_name)
        except ValueError:
            continue
    
    return relevant_tables if relevant_tables else all_tables


def build_union_query(cursor, columns, start_timestamp=None, end_timestamp=None, order_by='timestamp', device_id=None):
    """Bouw UNION ALL query over relevante tabellen (optioneel gefilterd op één device)"""
    tables = get_tables_for_timerange(cursor, start_timestamp, end_timestamp)
    
    if not tables:
        if settings.get('debug_logging'):
            print("⚠️ build_union_query: Geen tabellen gevonden voor tijdsbereik")
        return None, None
    
    if settings.get('debug_logging'):
        print(f"🔍 build_union_query: Relevante tabellen: {tables}")
        if start_timestamp:
            print(f"   → Start timestamp: {start_timestamp} ({datetime.fromtimestamp(start_timestamp)})")
        if end_timestamp:
            print(f"   → End timestamp: {end_timestamp} ({datetime.fromtimestamp(end_timestamp)})")
    
    # Bouw SELECT queries voor elke tabel
    column_list = ', '.join(columns)
    queries = []
    
    for table in tables:
        if start_timestamp or end_timestamp or device_id is not None:
            where_clauses = []
            if start_timestamp:
                where_clauses.append(f'timestamp >= {int(start_timestamp)}')
            if end_timestamp:
                where_clauses.append(f'timestamp <= {int(end_timestamp)}')
            if device_id is not None:
                where_clauses.append(f'device_id = {int(device_id)}')
            where_clause = ' AND '.join(where_clauses)
            queries.append(f'SELECT {column_list} FROM {table} WHERE {where_clause}')
        else:
            queries.append(f'SELECT {column_list} FROM {table}')
    
    # Combineer met UNION ALL en sorteer
    full_query = ' UNION ALL '.join(queries)
    if order_by:
        full_query = f'SELECT * FROM ({full_query}) ORDER BY {order_by}'
    
    return full_query, len(tables)


def init_database():
    """Initialiseer database met partitioned table systeem"""
    try:
        # Zorg dat de src directory bestaat
        db_dir = os.path.dirname(DB_FILE)
        if db_dir and not os.path.exists(db_dir):
            os.makedirs(db_dir)
        
        conn = sqlite3.connect(DB_FILE, timeout=30)
        cursor = conn.cursor()
        
        # Optimalisatie: WAL mode voor betere concurrent read/write performance
        cursor.execute('PRAGMA journal_mode=WAL')
        cursor.execute('PRAGMA synchronous=NORMAL')
        cursor.execute('PRAGMA temp_store=MEMORY')
        cursor.execute('PRAGMA wal_autocheckpoint=1000')
        
        # Upgrade bestaande tabellen en maak tabel voor vandaag aan
        migrate_device_column(cursor)
        today_table = get_table_name()
        ensure_table_exists(cursor, today_table)
        
        conn.commit()
        conn.close()
        print(f"Database geïnitialiseerd: {DB_FILE} (WAL mode, partitioned)")
        print(f"Actieve tabel: {today_table}")
        retention_days = settings.get('data_retention_days')
        if retention_days > 0:
            print(f"Data retentie actief: {retention_days} dagen")
        else:
            print("Data retentie: oneindig (alle data wordt bewaard)")
    except Exception as e:
        print(f"FOUT: Kan database niet initialiseren: {e}")
        print("Controleer schrijfrechten en of het bestand niet corrupt is.")
        raise


def cleanup_old_data():
    """Verwijder oude data op basis van retention policy (DROP oude tabellen)"""
    retention_days = settings.get('data_retention_days')  # 0 = oneindig, anders aantal dagen
    if retention_days == 0:
        return  # Geen cleanup als retentie oneindig is
    
    try:
        cutoff_date = datetime.now() - timedelta(days=retention_days)
        conn = sqlite3.connect(DB_FILE, timeout=30)
        cursor = conn.cursor()
        
        # Haal alle dag-tabellen op (metingen + houtvocht-weerstand)
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' "
                       "AND (name LIKE 'measurements_%' OR name LIKE 'wood_resistance_%') ORDER BY name")
        all_tables = [row[0] for row in cursor.fetchall()]
        dropped_count = 0

        for table_name in all_tables:
            # Parse datum uit tabel naam (prefix_YYYYMMDD)
            try:
                date_str = table_name.rsplit('_', 1)[1]
                table_date = datetime.strptime(date_str, '%Y%m%d')
                
                # Drop tabel als ouder dan retention period
                if table_date < cutoff_date:
                    cursor.execute(f'DROP TABLE IF EXISTS {table_name}')
                    dropped_count += 1
                    print(f"✓ Tabel {table_name} verwijderd (ouder dan {retention_days} dagen)")
            except ValueError:
                # Ongeldige tabel naam, skip
                continue
        
        if dropped_count > 0:
            conn.commit()
            # VACUUM om ruimte vrij te geven
            cursor.execute('VACUUM')
            print(f"Data cleanup voltooid: {dropped_count} tabel(len) verwijderd")
        
        conn.close()
    except Exception as e:
        print(f"Waarschuwing: Data cleanup gefaald: {e}")
