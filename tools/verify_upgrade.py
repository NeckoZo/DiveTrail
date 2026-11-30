"""Check an emitted update on isolated copies of an actual portable or setup release."""

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import sqlite3
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
if __name__ == '__main__':
    sys.path.insert(0, str(ROOT))


def embedded_zip(exe, resource, dest):
    command = r'''
$ErrorActionPreference = 'Stop'
$assembly = [Reflection.Assembly]::LoadFile($env:MATCHLOG_VERIFY_EXE)
$stream = $assembly.GetManifestResourceStream($env:MATCHLOG_VERIFY_RESOURCE)
if ($null -eq $stream) { throw 'Missing embedded archive' }
$file = [IO.File]::Create($env:MATCHLOG_VERIFY_ZIP)
try { $stream.CopyTo($file) } finally { $file.Dispose(); $stream.Dispose() }
'''
    env = dict(os.environ, MATCHLOG_VERIFY_EXE=str(exe.resolve()), MATCHLOG_VERIFY_RESOURCE=resource,
               MATCHLOG_VERIFY_ZIP=str(dest.resolve()))
    subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', command],
                   env=env, check=True)


def sha(path):
    if not path.exists():
        return None
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def seed_portable_data(target):
    """Create a synthetic match and settings with the base release's own data model."""
    command = """
from datetime import datetime, timezone
from pathlib import Path
from PIL import Image
from matchlog.storage import Store

store = Store(Path('portable-data').resolve())
try:
    store.configure({'self_name': 'UpgradeFixture', 'friends': ['SquadFixture']})
    store.create_manual({'time': datetime.now(timezone.utc).isoformat(), 'placement': 5, 'delta': 16})
    screenshot = store.root / 'capture/summary/summary-fixture.png'
    screenshot.parent.mkdir(parents=True, exist_ok=True)
    Image.new('RGB', (8, 8), (40, 128, 160)).save(screenshot)
finally:
    store.db.close()
"""
    run_runtime(target, command)


def run_runtime(target, command):
    from tools.verify_portable import clean_env

    subprocess.run([str(target / 'runtime/python.exe'), '-B', '-X', 'utf8', '-c', command],
                   cwd=target, env=clean_env(), check=True, timeout=30)


def verify_portable_launch(target, work):
    from tools.verify_portable import clean_env, verify_window

    command = """
from pathlib import Path
from PIL import Image
from matchlog.storage import Store
from matchlog.heroes import HeroRecognizer
from matchlog.screen_scout import ScreenScout

assert not ScreenScout().requires_text
with Image.open('ui/assets/heroes/references/ash/roster.png') as face:
    assert HeroRecognizer().identify(face) == '艾许'

store = Store(Path('portable-data').resolve())
try:
    assert store.settings()['self_name'] == 'UpgradeFixture'
    assert store.settings()['friends'] == ['SquadFixture']
    rows = store.all()
    assert len(rows) == 1 and rows[0]['record_origin'] == 'manual'
    assert rows[0]['summary']['placement'] == 5
    assert rows[0]['rank']['delta'] == 16
    with Image.open(store.root / 'capture/summary/summary-fixture.png') as screenshot:
        assert screenshot.getpixel((0, 0)) == (40, 128, 160)
finally:
    store.db.close()
"""
    run_runtime(target, command)
    # The launcher smoke expects a fresh profile. Its generated data stays in the isolated test directory.
    data = target / 'portable-data'
    data.rename(work / 'seed-data')
    proxy = 'http://127.0.0.1:9'
    env = dict(clean_env(), HTTP_PROXY=proxy, HTTPS_PROXY=proxy, ALL_PROXY=proxy,
               NO_PROXY='127.0.0.1,localhost')
    verify_window(target, env)


def verify_portable_rejections(command, target, paths):
    expected = {name: sha(target / name) for name in paths}
    for name in ('.apex-matchlog-install', '.divetrail-install'):
        marker = target / name
        assert not marker.exists()
        marker.write_text('synthetic installed edition marker', encoding='ascii')
        try:
            result = subprocess.run(command, cwd=target, capture_output=True, encoding='utf-8', timeout=30)
            assert result.returncode != 0 and '安装版' in result.stdout, result
        finally:
            marker.unlink()
    app = target / 'app.py'
    original = app.read_bytes()
    try:
        app.write_bytes(original + b'\n# synthetic local modification\n')
        result = subprocess.run(command, cwd=target, capture_output=True, encoding='utf-8', timeout=30)
        assert result.returncode != 0 and 'app.py' in result.stdout, result
    finally:
        app.write_bytes(original)
    assert not (target / '.matchlog-update-journal').exists()
    assert expected == {name: sha(target / name) for name in expected}


def stage_baseline(base, target, installed):
    private = {'data', 'portable-data', '.git'}
    if base.is_dir():
        base = base.absolute()
        assert base == base.resolve() and base.is_relative_to((ROOT / 'output').resolve()), base
        assert not any(child.name.casefold() in private for child in base.iterdir()), base
        for path in base.rglob('*'):
            attrs = getattr(path.lstat(), 'st_file_attributes', 0)
            assert not attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT and not path.is_symlink(), path
        shutil.copytree(base, target)
        return
    with ZipFile(base) as original:
        for name in original.namelist():
            parts = PurePosixPath(name).parts
            assert parts and all(':' not in part and '\\' not in part and part not in {'..', '/'}
                                 for part in parts), name
            relative = parts[int(not installed):]
            assert not relative or relative[0].casefold() not in private, name
            if name.endswith('/'):
                continue
            assert relative, name
            dest = target.joinpath(*relative)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(original.read(name))


def verify(update, base, via=None):
    from tools.apply_update import planned_changes

    output = ROOT / 'output'
    output.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix='matchlog-upgrade-check-', dir=output,
                            ignore_cleanup_errors=True) as work:
        work = Path(work)
        payload = work / 'update.zip'
        embedded_zip(update, 'MatchLogUpdate', payload)
        with ZipFile(payload) as patch:
            manifest = json.loads(patch.read('manifest.json'))
            script = Path(patch.extract('apply_update.py', work))
        installed = base.suffix.lower() == '.exe'
        portable_transition = manifest.get('portable_transition') is True
        if portable_transition and installed:
            raise ValueError('The transition upgrade verifier requires an old portable ZIP.')
        if installed:
            old_payload = work / 'old.zip'
            embedded_zip(base, 'MatchLogPayload', old_payload)
        else:
            old_payload = base
        target = work / ('安装副本' if installed else '便携副本')
        stage_baseline(old_payload, target, installed)
        version_file = target / 'ui/changelog.json'
        version = json.loads(version_file.read_text(encoding='utf-8'))['version']
        if installed:
            (target / '.apex-matchlog-install').write_text(version + '.0', encoding='ascii')
        # The verifier never opens the active Documents or portable edition.
        # A seeded portable data tree inside either edition's program folder checks the updater's write boundary.
        data = target / 'portable-data'
        assert not data.exists(), 'The baseline must not contain user data.'
        if portable_transition:
            seed_portable_data(target)
        else:
            data.mkdir()
            with sqlite3.connect(data / 'matches.sqlite3') as db:
                db.execute('CREATE TABLE verify_upgrade (record TEXT NOT NULL)')
                db.execute("INSERT INTO verify_upgrade VALUES ('keep this match')")
            db.close()
            (data / 'summary.webp').write_bytes(b'synthetic screenshot')
        start_version = version
        if via:
            assert portable_transition and not installed
            intermediate = work / 'intermediate'
            intermediate.mkdir()
            package = intermediate / 'update.zip'
            embedded_zip(via, 'MatchLogUpdate', package)
            with ZipFile(package) as prior:
                entrypoint = prior.extract('apply_update.py', intermediate)
                intermediate_version = json.loads(prior.read('manifest.json'))['target']
            saved = {p.relative_to(data): sha(p) for p in data.rglob('*') if p.is_file()}
            subprocess.run([str(target / 'runtime/python.exe'), '-B', '-X', 'utf8',
                            entrypoint, str(package), str(target)], cwd=target, check=True, timeout=60)
            assert {p.relative_to(data): sha(p) for p in data.rglob('*') if p.is_file()} == saved
            version = json.loads(version_file.read_text(encoding='utf-8'))['version']
            assert version == intermediate_version
        changes = planned_changes(target, manifest, version)
        data_files = {path.relative_to(target).as_posix() for path in data.rglob('*') if path.is_file()}
        untouched = {name: sha(target / name) for name in (
            'Apex MatchLog.exe', *data_files, *manifest['runtime']) if name not in changes}
        command = [str(target / 'runtime/python.exe'), '-B', '-X', 'utf8',
                   str(script), str(payload), str(target)]
        if portable_transition:
            verify_portable_rejections(command, target, {*changes, *untouched})
        subprocess.run(command, cwd=target, check=True, timeout=45)
        for name, (_, expected) in changes.items():
            if installed and name == 'portable-entry.py':
                name = 'matchlog-entry.py'
            assert sha(target / name) == expected, name
        assert json.loads(version_file.read_text(encoding='utf-8'))['version'] == manifest['target']
        if installed:
            assert (target / '.apex-matchlog-install').read_text() == manifest['target'] + '.0'
        subprocess.run(command, cwd=target, check=True, timeout=45)
        assert all(sha(target / name) == digest for name, digest in untouched.items())
        assert data_files == {path.relative_to(target).as_posix() for path in data.rglob('*') if path.is_file()}
        assert not (target / '.matchlog-update-journal').exists()
        origin = f'{start_version} -> {version}' if via else version
        print(f'{origin} {"installed" if installed else "portable"}: updated twice, data and runtime unchanged')
        if portable_transition:
            verify_portable_launch(target, work)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('update', type=Path)
    parser.add_argument('bases', nargs='+', type=Path)
    parser.add_argument('--via', type=Path, help='Apply this archived portable updater to each baseline first')
    args = parser.parse_args()
    for source in args.bases:
        verify(args.update, source, via=args.via)
