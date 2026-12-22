"""Zelf-update vanuit de header: nieuwste GitHub-release downloaden (zip), bestanden vervangen,
dependencies installeren als requirements.txt veranderd is, en herstarten.

Veiligheidsnet (rollback naar de vorige versie):
- Vóór het kopiëren gaat elk te overschrijven bestand in een backup-zip (src/update/backup.zip), met in
  pending.json welke bestanden nieuw zijn. Fout bij kopiëren, pip of de rooktest -> alles terugzetten.
- Na de herstart moet de nieuwe versie 30 s draaien (confirm_healthy). Crasht hij eerder en start de app
  opnieuw, dan ziet startup_guard() een niet-bevestigde update en zet de vorige versie terug.

Dit bestand importeert bewust geen dash/flask: de guard draait bovenaan app.py, vóór alle andere imports.

ponytail: bestanden die in de nieuwe release verdwenen zijn blijven staan (onschadelijk); git-clones worden
overgeslagen (daar werk je met git pull); geen handtekening-controle, vertrouwt op GitHub + HTTPS.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile

from packaging.version import InvalidVersion, Version

APP_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.path.join(APP_DIR, 'src', 'update')
PENDING = os.path.join(STATE_DIR, 'pending.json')
RESULT = os.path.join(STATE_DIR, 'result.json')
BACKUP = os.path.join(STATE_DIR, 'backup.zip')
RELEASES_URL = 'https://api.github.com/repos/CervezaStallone/ClimateMonitor/releases'
SKIP_TOP = ('.git', '.github', 'img', 'src', 'logs', '.venv')   # staat niet in de zip of is data
CHECK_EVERY = 3600
HEALTHY_AFTER = 30          # seconden draaien voordat een update als geslaagd telt
MAX_DOWNLOAD = 100 * 1024 * 1024
SMOKE = (
    "import importlib, pathlib\n"
    "for p in sorted(pathlib.Path('.').glob('*.py')):\n"
    "    compile(p.read_bytes(), str(p), 'exec')\n"
    "    if p.stem not in ('app', 'test_app'): importlib.import_module(p.stem)\n"   # app.py start threads
)

_lock = threading.Lock()
_cache = {'at': 0.0, 'info': None, 'busy': False, 'error': None}
_status = {'state': 'idle'}   # idle | downloading | installing | restarting


# --- versie en nieuwste release ---------------------------------------------------------------

def current_version():
    """Versie uit pyproject.toml op schijf (na een update dus al de nieuwe, ook voor de herstart)."""
    with open(os.path.join(APP_DIR, 'pyproject.toml'), encoding='utf-8') as f:
        return Version(re.search(r'^version\s*=\s*"([^"]+)"', f.read(), re.M).group(1))


def pick_release(releases, current):
    """Nieuwste release boven `current`; pre-releases alleen als je zelf al op een pre-release zit."""
    best = None
    for rel in releases:
        if rel.get('draft') or (rel.get('prerelease') and not current.is_prerelease):
            continue
        try:
            version = Version(rel['tag_name'].lstrip('v'))
        except (InvalidVersion, KeyError):
            continue
        if version > current and (best is None or version > best[0]):
            best = (version, rel)
    if best is None:
        return None
    return {'version': str(best[0]), 'tag': best[1]['tag_name'], 'zip': best[1]['zipball_url']}


def _refresh():
    try:
        request = urllib.request.Request(RELEASES_URL, headers={'User-Agent': 'climate-monitor-updater',
                                                                'Accept': 'application/vnd.github+json'})
        with urllib.request.urlopen(request, timeout=10) as response:
            _cache['info'] = pick_release(json.load(response), current_version())
        _cache['at'] = time.time()
        _cache['error'] = None
    except Exception as e:
        _cache['error'] = str(e)
        print(f"Update-check mislukt: {e}")
        _cache['at'] = time.time() - CHECK_EVERY + 300   # over 5 minuten opnieuw
    finally:
        _cache['busy'] = False


def available():
    """Gecachte info over een nieuwere release ({version, tag, zip}) of None. Ververst op de achtergrond."""
    if os.path.isdir(os.path.join(APP_DIR, '.git')):
        return None
    if time.time() - _cache['at'] > CHECK_EVERY and not _cache['busy']:
        _cache['busy'] = True
        threading.Thread(target=_refresh, daemon=True, name='update-check').start()
    return _cache['info']


def checking():
    """True zolang de check op de achtergrond loopt."""
    return _cache['busy']


def check_now():
    """Meteen bij GitHub kijken (knop in Settings). Geeft (uitkomst, detail):
    'available' (versie), 'current' (versie), 'failed' (fout), 'git' of 'busy'."""
    if os.path.isdir(os.path.join(APP_DIR, '.git')):
        return 'git', None
    if _status['state'] != 'idle':
        return 'busy', None
    _refresh()
    if _cache['error']:
        return 'failed', _cache['error']
    if _cache['info']:
        return 'available', _cache['info']['version']
    return 'current', str(current_version())


# --- status -----------------------------------------------------------------------------------

def _read(path):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _write(path, data):
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(data, f)


def status():
    """{'state': ..., 'failed': foutmelding van de laatste mislukte update of None}."""
    result = _read(RESULT)
    failed = result['message'] if result and not result['ok'] and time.time() - result['at'] < 86400 else None
    return {**_status, 'failed': failed}


def _finish(ok, message):
    _write(RESULT, {'ok': ok, 'message': message, 'at': time.time()})


# --- bestanden ----------------------------------------------------------------------------------

def _download(url, dest):
    """Zipball downloaden en uitpakken; geeft de map met de release-bestanden terug."""
    request = urllib.request.Request(url, headers={'User-Agent': 'climate-monitor-updater'})
    zip_path = os.path.join(dest, 'release.zip')
    with urllib.request.urlopen(request, timeout=30) as response, open(zip_path, 'wb') as out:
        size = 0
        while chunk := response.read(1 << 16):
            size += len(chunk)
            if size > MAX_DOWNLOAD:
                raise ValueError('download too large')
            out.write(chunk)
    extract = os.path.join(dest, 'new')
    with zipfile.ZipFile(zip_path) as z:
        for name in z.namelist():
            if os.path.isabs(name) or '..' in name.replace('\\', '/').split('/'):
                raise ValueError(f'unsafe path in zip: {name}')
        z.extractall(extract)
    (root,) = os.listdir(extract)    # GitHub zipball: één map <owner>-<repo>-<sha>
    return os.path.join(extract, root)


def _release_files(root):
    for dirpath, _, names in os.walk(root):
        for name in names:
            rel = os.path.relpath(os.path.join(dirpath, name), root)
            if rel.split(os.sep)[0] not in SKIP_TOP:
                yield rel


def _pip(requirements):
    done = subprocess.run([sys.executable, '-m', 'pip', 'install', '--quiet', '-r', requirements],
                          capture_output=True, text=True, timeout=900)
    if done.returncode:
        raise RuntimeError('pip install failed: ' + (done.stderr.strip().splitlines() or ['?'])[-1])


def _check_writable(existing):
    """PermissionError als de app haar eigen bestanden niet mag vervangen (service zonder schrijfrecht)."""
    probe = os.path.join(APP_DIR, '.update-probe')
    try:
        for rel in existing:
            with open(os.path.join(APP_DIR, rel), 'r+b'):
                pass
        with open(probe, 'wb'):
            pass
        os.remove(probe)
    except PermissionError as e:
        raise PermissionError(f'no write access to {e.filename}; run the service install script again '
                              'as administrator') from None


def rollback(pending):
    """Zet de bestanden uit de backup terug, verwijder nieuwe bestanden, herstel dependencies."""
    if os.path.exists(BACKUP):
        with zipfile.ZipFile(BACKUP) as z:
            z.extractall(APP_DIR)
    for rel in pending.get('created', []):
        try:
            os.remove(os.path.join(APP_DIR, rel))
        except OSError:
            pass
    if pending.get('pip'):
        try:
            _pip(os.path.join(APP_DIR, 'requirements.txt'))   # nu weer de oude lijst
        except Exception as e:
            print(f"Rollback: oude dependencies terugzetten mislukt: {e}")
    try:
        os.remove(PENDING)
    except OSError:
        pass


def _apply(info):
    tmp = tempfile.mkdtemp(prefix='xy-update-')
    pending = None
    try:
        _status['state'] = 'downloading'
        root = _download(info['zip'], tmp)
        if not os.path.exists(os.path.join(root, 'app.py')):
            raise ValueError('release has no app.py')
        _status['state'] = 'installing'

        files = list(_release_files(root))
        os.makedirs(STATE_DIR, exist_ok=True)
        existing = [rel for rel in files if os.path.exists(os.path.join(APP_DIR, rel))]
        _check_writable(existing)   # vóór de eerste wijziging: anders mislukt ook de rollback
        with zipfile.ZipFile(BACKUP, 'w', zipfile.ZIP_DEFLATED) as z:
            for rel in existing:
                z.write(os.path.join(APP_DIR, rel), rel)
        old_requirements = open(os.path.join(APP_DIR, 'requirements.txt'), 'rb').read()
        new_requirements = open(os.path.join(root, 'requirements.txt'), 'rb').read()
        pending = {'from': str(current_version()), 'to': info['version'], 'boots': 0, 'pip': False,
                   'created': [rel for rel in files if rel not in existing]}
        _write(PENDING, pending)   # vóór het kopiëren: ook bij een crash halverwege is er een terugweg

        for rel in files:
            target = os.path.join(APP_DIR, rel)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.copy2(os.path.join(root, rel), target)

        if new_requirements != old_requirements:
            pending['pip'] = True
            _write(PENDING, pending)
            _pip(os.path.join(APP_DIR, 'requirements.txt'))

        env = {**os.environ, 'DATABASE_FILE': os.path.join(tmp, 'smoke.db')}
        done = subprocess.run([sys.executable, '-c', SMOKE], cwd=APP_DIR, env=env, capture_output=True,
                              text=True, timeout=180)
        if done.returncode:
            raise RuntimeError('new version does not start: ' + (done.stderr.strip().splitlines() or ['?'])[-1])
    except Exception as e:
        message = f'{type(e).__name__}: {e}'
        if pending is not None:
            try:
                rollback(pending)
            except Exception as again:   # anders blijft de status voor altijd op 'installing'
                message += f' (rollback failed: {again})'
        _finish(False, message)
        _status['state'] = 'idle'
        return
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        _lock.release()
    _status['state'] = 'restarting'
    time.sleep(2)   # de browser krijgt de status 'restarting' nog te zien
    restart()


def start_update():
    """Start de update op de achtergrond. False als er al een loopt of er niets te updaten valt."""
    info = _cache['info']
    if info is None or not _lock.acquire(blocking=False):
        return False
    threading.Thread(target=_apply, args=(info,), daemon=True, name='update').start()
    return True


# --- herstart en guard ---------------------------------------------------------------------------

def restart():
    """Beëindig het proces. Onder systemd of run-app.cmd start de supervisor hem opnieuw; anders doen we
    dat zelf, met een korte pauze zodat de poort eerst vrijkomt."""
    if not (os.environ.get('INVOCATION_ID') or os.environ.get('XY_SUPERVISED')):
        os.makedirs(os.path.join(APP_DIR, 'logs'), exist_ok=True)
        log = open(os.path.join(APP_DIR, 'logs', 'app.log'), 'ab')
        flags = {'creationflags': 0x00000008 | 0x00000200} if os.name == 'nt' else {'start_new_session': True}
        subprocess.Popen([sys.executable, '-c',
                          'import subprocess,sys,time;time.sleep(3);subprocess.Popen(sys.argv[1:])',
                          sys.executable, os.path.join(APP_DIR, 'app.py')],
                         cwd=APP_DIR, stdout=log, stderr=log, stdin=subprocess.DEVNULL, **flags)
    os._exit(0)


def startup_guard():
    """Bovenaan app.py: tweede start van een nog niet bevestigde update = die update is mislukt."""
    pending = _read(PENDING)
    if not pending:
        return
    if pending['boots'] >= 1:
        print(f"✗ Update naar {pending['to']} werd niet stabiel - terug naar {pending['from']}")
        rollback(pending)
        _finish(False, f"Version {pending['to']} did not start properly; rolled back to {pending['from']}")
        restart()
    pending['boots'] += 1
    _write(PENDING, pending)


def confirm_healthy():
    """Aanroepen zodra de server draait: na HEALTHY_AFTER s telt een lopende update als geslaagd."""
    def confirm():
        pending = _read(PENDING)
        if pending:
            try:
                os.remove(PENDING)
            except OSError:
                pass
            _finish(True, f"Updated from {pending['from']} to {pending['to']}")
            print(f"✓ Update naar {pending['to']} bevestigd")
    if os.path.exists(PENDING):
        threading.Timer(HEALTHY_AFTER, confirm).start()


if __name__ == '__main__':
    cur = Version('2.3.1b3')
    rels = [{'tag_name': 'v2.3.1-beta3', 'prerelease': True, 'zipball_url': 'a'},
            {'tag_name': 'v2.3.1-beta4', 'prerelease': True, 'zipball_url': 'b'},
            {'tag_name': 'v2.4.0', 'prerelease': False, 'zipball_url': 'c'},
            {'tag_name': 'v9.9.9', 'prerelease': False, 'draft': True, 'zipball_url': 'd'},
            {'tag_name': 'nonsense', 'zipball_url': 'e'}]
    assert pick_release(rels, cur)['tag'] == 'v2.4.0'
    assert pick_release(rels[:2], cur)['tag'] == 'v2.3.1-beta4'
    assert pick_release(rels[:2], Version('2.3.0')) is None          # stabiel ziet geen pre-releases
    assert pick_release(rels[:1], cur) is None                      # zelfde versie

    # rollback: overschreven bestand terug, nieuw bestand weg
    import zipfile as _zf
    saved = (BACKUP, PENDING, APP_DIR)
    with tempfile.TemporaryDirectory() as d:
        BACKUP, PENDING, APP_DIR = os.path.join(d, 'b.zip'), os.path.join(d, 'p.json'), d
        open(os.path.join(d, 'old.py'), 'w').write('new')
        open(os.path.join(d, 'fresh.py'), 'w').write('x')
        with _zf.ZipFile(BACKUP, 'w') as z:
            z.writestr('old.py', 'old')
        rollback({'created': ['fresh.py']})
        assert open(os.path.join(d, 'old.py')).read() == 'old' and not os.path.exists(os.path.join(d, 'fresh.py'))
        BACKUP, PENDING, APP_DIR = saved
    print('ok')
