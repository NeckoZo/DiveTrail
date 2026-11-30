"""Build one small offline Windows update from known compatible release ZIPs."""

import argparse
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.apply_update import (LEGACY_LAUNCHER, PORTABLE_LAUNCHER, PORTABLE_TRANSITION_FILES, VERSION, VERSION_FILE,
                                checked_path, program_file, recognition_asset, sha)
from tools.build_portable import OCR_MODELS, ROOT, bundle_application, compile_executable, copy, make_version_file, sha256


def release_inventory(archive):
    with ZipFile(archive) as bundle:
        groups = [item.filename.split('/', 1) for item in bundle.infolist() if not item.is_dir()]
        if not groups or any(len(parts) != 2 for parts in groups) or len({parts[0] for parts in groups}) != 1:
            raise ValueError(f'Expected a single complete portable release folder in {archive.name}')
        entries = {relative: f'{folder}/{relative}' for folder, relative in groups}
        if len(entries) != len(groups):
            raise ValueError(f'Duplicate entries in {archive.name}')
        version = json.loads(bundle.read(entries[VERSION_FILE]))['version']
        lock = bundle.read(entries['runtime/requirements.lock']).decode('ascii')
        locked = dict(line.split('==', 1) for line in lock.splitlines())
        for line in (ROOT / 'requirements.txt').read_text().splitlines():
            if line and not line.startswith('#'):
                requirement = Requirement(line)
                locked_version = locked.get(canonicalize_name(requirement.name))
                if locked_version is None or locked_version not in requirement.specifier:
                    raise ValueError(f'{archive.name} does not meet the new release dependency {requirement}')
        runtime = {name: (bundle.getinfo(path).CRC, bundle.getinfo(path).file_size)
                   for name, path in entries.items() if name.startswith('runtime/')}
        runtime_check = ('runtime/requirements.lock', 'runtime/python313.dll', 'runtime/python.exe', *(
            f'runtime/site-packages/rapidocr/models/{name}' for name in OCR_MODELS))
        fingerprint = {name: hashlib.sha256(bundle.read(entries[name])).hexdigest() for name in runtime_check}
        files = {name: hashlib.sha256(bundle.read(path)).hexdigest()
                 for name, path in entries.items() if program_file(name)}
    return version, runtime, fingerprint, files


def build(bases, installed, output):
    version = json.loads((ROOT / VERSION_FILE).read_text(encoding='utf-8'))['version']
    if not VERSION.fullmatch(version):
        raise ValueError('Expected a three-part target version')
    if not version.startswith('0.'):
        raise ValueError('The legacy updater supports 0.x only. Use the full DiveTrail setup or portable release.')
    output.mkdir(parents=True, exist_ok=True)
    release = output / f'Apex-MatchLog-{version}-update-win-x64.exe'
    with TemporaryDirectory(prefix='matchlog-update-', dir=output) as work:
        work = Path(work)
        target = work / 'program'
        bundle_application(target)
        copy(ROOT / 'tools/portable_entry.py', target / 'portable-entry.py')
        paths = {path.relative_to(target).as_posix(): path for path in target.rglob('*') if path.is_file()}
        after = {name: sha256(path) for name, path in paths.items()}
        if any(not program_file(name) for name in after):
            raise ValueError('The application contains a path not supported by the offline updater')
        fingerprint = None
        compatible_runtime = None
        versions = {}
        for base in bases:
            current, runtime, runtime_check, before = release_inventory(base)
            if (not VERSION.fullmatch(current) or current in versions
                    or tuple(map(int, current.split('.'))) >= tuple(map(int, version.split('.')))):
                raise ValueError(f'Unexpected base version {current}')
            if compatible_runtime is not None and (compatible_runtime != runtime or fingerprint != runtime_check):
                raise ValueError(f'{base.name} uses a different runtime. Upgrade with a full release.')
            compatible_runtime, fingerprint = runtime, runtime_check
            versions[current] = {name: [before.get(name), after.get(name)]
                                 for name in sorted(before.keys() | after.keys())
                                 if before.get(name) != after.get(name)}
        if not set(installed) <= versions.keys():
            raise ValueError('Every installed base must have a matching portable baseline')
        payload = work / 'update.zip'
        with ZipFile(payload, 'w', ZIP_DEFLATED, compresslevel=9) as archive:
            archive.write(ROOT / 'tools/apply_update.py', 'apply_update.py')
            archive.writestr('manifest.json', json.dumps({
                'target': version, 'runtime': fingerprint, 'versions': versions, 'installed': installed,
            }, ensure_ascii=False))
            names = {name for changes in versions.values() for name, (_, new) in changes.items() if new}
            for name in sorted(names):
                archive.write(paths[name], 'files/' + name)
        version_file = work / 'update-version.cs'
        make_version_file(version_file, version, 'Apex MatchLog Update')
        pending = work / release.name
        compile_executable(pending, '/r:System.IO.Compression.dll', f'/resource:{payload},MatchLogUpdate',
                           str(version_file), str(ROOT / 'tools/windows_upgrade.cs'))
        pending.replace(release)
    print(json.dumps({'path': str(release), 'bytes': release.stat().st_size, 'sha256': sha256(release),
                      'portable_versions': sorted(versions), 'installed_versions': installed}))


def historical_files(archives, retained):
    """Inventory official 0.x files which earlier deltas could leave on disk."""
    digests = set()
    for path in archives:
        version, _, _, files = release_inventory(path)
        if not VERSION.fullmatch(version) or not version.startswith('0.'):
            raise ValueError(f'{path.name}: expected an archived 0.x portable release.')
        with ZipFile(path) as archive:
            launchers = [name for name in archive.namelist() if name.endswith('/Apex MatchLog.exe')
                         and name.count('/') == 1]
            if len(launchers) != 1:
                raise ValueError(f'{path.name}: expected one original portable launcher.')
            digests.add(hashlib.sha256(archive.read(launchers[0])).hexdigest())
        for name in retained.keys() & files.keys():
            retained[name].add(files[name])
    return sorted(digests)


def build_portable_transition(target_zip, baselines, output, legacy_launcher_zips=()):
    version, _, runtime, _ = release_inventory(target_zip)
    current_release = json.loads((ROOT / VERSION_FILE).read_text(encoding='utf-8'))['version']
    if not VERSION.fullmatch(version) or version != current_release or version.startswith('0.'):
        raise ValueError('Use the current full DiveTrail portable ZIP as the target.')

    with ZipFile(target_zip) as bundle:
        files = {}
        for item in bundle.infolist():
            if item.is_dir():
                continue
            _, name = item.filename.split('/', 1)
            if program_file(name) or name in PORTABLE_TRANSITION_FILES:
                files[name] = bundle.read(item)
    if not {'DiveTrail.exe', 'portable-entry.py', 'README.md', VERSION_FILE} <= files.keys():
        raise ValueError('The target archive lacks required portable files.')
    if LEGACY_LAUNCHER in files:
        raise ValueError('The target portable ZIP must contain only the DiveTrail launcher.')
    expected = {name: hashlib.sha256(contents).hexdigest() for name, contents in files.items()}
    retained = {name: set() for name in files if recognition_asset(name)}
    legacy_launchers = historical_files(legacy_launcher_zips, retained)

    versions = {}
    retire_alias = {}
    target_version = tuple(map(int, version.split('.')))
    for baseline in baselines:
        baseline = baseline.resolve(strict=True)
        current = json.loads(checked_path(baseline, VERSION_FILE).read_text(encoding='utf-8'))['version']
        if (current in versions or not VERSION.fullmatch(current)
                or tuple(map(int, current.split('.'))) >= target_version):
            raise ValueError(f'Unexpected portable baseline version {current}.')
        legacy = current.startswith('0.')
        launcher = LEGACY_LAUNCHER if legacy else PORTABLE_LAUNCHER
        if (not checked_path(baseline, launcher).is_file()
                or not checked_path(baseline, 'portable-entry.py').is_file()):
            raise ValueError(f'{current}: baseline is not a portable build.')
        if any(sha(checked_path(baseline, name)) != digest for name, digest in runtime.items()):
            raise ValueError(f'{current}: baseline and target do not have the same runtime.')
        before = {name: sha(checked_path(baseline, name)) for name in files}
        for name in retained:
            if before[name]:
                retained[name].add(before[name])
        changes = {name: [before[name], expected[name]] for name in files if before[name] != expected[name]}
        if legacy:
            changes[LEGACY_LAUNCHER] = [sha(checked_path(baseline, LEGACY_LAUNCHER)), None]
        else:
            retire_alias[current] = before[PORTABLE_LAUNCHER]
        versions[current] = changes

    output.mkdir(parents=True, exist_ok=True)
    release = output / f'DiveTrail-{version}-portable-update-win-x64.exe'
    with TemporaryDirectory(prefix='divetrail-update-', dir=output) as work:
        work = Path(work)
        payload = work / 'update.zip'
        with ZipFile(payload, 'w', ZIP_DEFLATED, compresslevel=9) as archive:
            archive.write(ROOT / 'tools/apply_update.py', 'apply_update.py')
            archive.writestr('manifest.json', json.dumps({
                'target': version, 'runtime': runtime, 'versions': versions, 'installed': [],
                'portable_transition': True, 'legacy_launchers': legacy_launchers,
                'retire_alias': retire_alias, 'target_launcher': expected[PORTABLE_LAUNCHER],
                'retained_asset_hashes': {name: sorted(alternates) for name, digests in retained.items()
                                          if (alternates := digests - {expected[name]})
                                          and any(name in ch and ch[name][0] is None for ch in versions.values())},
            }))
            needed = {name for changes in versions.values() for name, (_, new) in changes.items() if new is not None}
            for name in sorted(needed):
                archive.writestr('files/' + name, files[name])
        version_file = work / 'update-version.cs'
        make_version_file(version_file, version, 'DiveTrail Portable Upgrade')
        pending = work / release.name
        compile_executable(pending, '/define:DIVETRAIL_PORTABLE', '/r:System.IO.Compression.dll',
                           f'/resource:{payload},MatchLogUpdate',
                           str(version_file), str(ROOT / 'tools/windows_upgrade.cs'))
        pending.replace(release)
    print(json.dumps({'path': str(release), 'bytes': release.stat().st_size, 'sha256': sha256(release),
                      'portable_versions': sorted(versions)}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', action='append', type=Path, default=[],
                        help='Portable ZIP for a supported starting version; repeat for additional releases')
    parser.add_argument('--installed-base', action='append', default=[],
                        help='Version whose installed program files were checked against the portable baseline')
    parser.add_argument('--target-zip', type=Path, help='Current DiveTrail portable ZIP for a brand transition')
    parser.add_argument('--base-folder', action='append', type=Path, default=[],
                        help='Pristine legacy portable folder for a brand transition; repeat for each version')
    parser.add_argument('--legacy-launcher-zip', action='append', type=Path, default=[],
                        help='Archived 0.x portable ZIP whose launcher earlier updates left in place; repeat as needed')
    parser.add_argument('--output', type=Path, default=ROOT / 'output/release')
    args = parser.parse_args()
    if args.target_zip and args.base_folder and not (args.base or args.installed_base):
        build_portable_transition(args.target_zip, args.base_folder, args.output.resolve(), args.legacy_launcher_zip)
    elif args.base and not (args.target_zip or args.base_folder or args.legacy_launcher_zip):
        build(args.base, args.installed_base, args.output.resolve())
    else:
        parser.error('Specify --target-zip with --base-folder, or use --base for a legacy build.')
