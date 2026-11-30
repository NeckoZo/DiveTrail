"""Apply an offline application update using the bundled Windows Python runtime."""

from contextlib import contextmanager
import ctypes
import hashlib
import json
import ntpath
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
from zipfile import ZipFile


VERSION_FILE = 'ui/changelog.json'
INSTALL_MARKER = '.apex-matchlog-install'
DIVETRAIL_INSTALL_MARKER = '.divetrail-install'
LEGACY_LAUNCHER = 'Apex MatchLog.exe'
PORTABLE_LAUNCHER = 'DiveTrail.exe'
PORTABLE_LAUNCHERS = {LEGACY_LAUNCHER, PORTABLE_LAUNCHER}
PORTABLE_TRANSITION_FILES = PORTABLE_LAUNCHERS | {'README.md'}
JOURNAL = '.matchlog-update-journal'
ENTRIES = {'portable-entry.py', 'matchlog-entry.py'}
PART = re.compile(r'[A-Za-z0-9_.-]+\Z')
VERSION = re.compile(r'\d+\.\d+\.\d+\Z', re.ASCII)
DIGEST = re.compile(r'[a-f0-9]{64}\Z')


class UpdateError(Exception):
    """An actionable error to show in the updater dialog."""


def program_file(name):
    if name in {'app.py', 'CHANGELOG.md', 'portable-entry.py', 'LICENSE', 'THIRD_PARTY_NOTICES.md', 'PRIVACY.md'}:
        return True
    parts = name.split('/')
    return (len(parts) > 1 and parts[0] in {'ui', 'matchlog'}
            and all(PART.fullmatch(part) and not part.startswith('.') and not part.endswith('.')
                    and not ntpath.isreserved(part) for part in parts)
            and parts[:4] != ['ui', 'assets', 'heroes', 'skins'])


def checked_path(root, name):
    path = root
    for part in name.split('/'):
        path /= part
        try:
            attrs = getattr(path.lstat(), 'st_file_attributes', 0)
        except FileNotFoundError:
            continue
        if attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT or path.is_symlink():
            raise UpdateError('软件目录中的程序文件不能链接到其他位置。')
    return path


def sha(path):
    try:
        with path.open('rb') as stream:
            return hashlib.file_digest(stream, 'sha256').hexdigest()
    except FileNotFoundError:
        return None


def validate_changes(changes, installed):
    if not isinstance(changes, dict) or len(changes) != len({name.casefold() for name in changes}):
        raise UpdateError('升级包中的文件列表无效。')
    for name, values in changes.items():
        allowed = (program_file(name) or (installed and name in {INSTALL_MARKER, 'matchlog-entry.py'})
                   or (not installed and name in PORTABLE_TRANSITION_FILES))
        if (not allowed
                or not isinstance(values, list) or len(values) != 2 or values[0] == values[1]
                or any(value is not None and not DIGEST.fullmatch(value) for value in values)):
            raise UpdateError('升级包中的文件列表无效。')


def flush_copy(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    with target.open('r+b') as stream:
        os.fsync(stream.fileno())


def retire(journal):
    with tempfile.TemporaryDirectory(prefix='.matchlog-patch-', dir=journal.parent,
                                     ignore_cleanup_errors=True) as work:
        journal.replace(Path(work) / 'retired')


def restore(root, journal, installed):
    changes = json.loads(checked_path(journal, 'changes.json').read_text(encoding='utf-8'))
    validate_changes(changes, installed)
    paths = {name: checked_path(root, name) for name in changes}
    backups = {name: checked_path(journal, 'before/' + name) for name in changes}
    for name, (old, new) in changes.items():
        if sha(paths[name]) not in {old, new} or (old is not None and sha(backups[name]) != old):
            raise UpdateError('升级中断后的备份或程序文件已被修改。请保留软件目录以便恢复。')
    for name in sorted(changes, key=lambda name: name in ENTRIES):
        old, _ = changes[name]
        dest = paths[name]
        if old is None:
            dest.unlink(missing_ok=True)
        elif sha(dest) != old:
            replacement = checked_path(journal, 'restore-tmp')
            flush_copy(backups[name], replacement)
            replacement.replace(dest)
    retire(journal)


@contextmanager
def update_lock(root, installed):
    from ctypes import wintypes

    key = hashlib.sha256(str(root).casefold().encode()).hexdigest()[:12]
    name = r'Local\AftermatchDesktop' if installed else fr'Local\MatchLogPortable-{key}'
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateMutexW(None, False, name)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if ctypes.get_last_error() == 183:
            raise UpdateError('Apex MatchLog 正在运行或升级。关闭窗口后请重新运行升级程序。')
        yield
    finally:
        kernel.CloseHandle(handle)


def install_changes(root, archive, changes, marker, installed):
    paths = {name: checked_path(root, name) for name in changes}
    for name, (old, _) in changes.items():
        if sha(paths[name]) != old:
            raise UpdateError(f'程序文件和此版本发布包不一致，请使用原版程序升级。\n{name}')
    journal = root / JOURNAL
    with tempfile.TemporaryDirectory(prefix='.matchlog-patch-', dir=root,
                                     ignore_cleanup_errors=True) as work:
        prepared = Path(work) / 'prepared'
        prepared.mkdir()
        for name, (old, new) in changes.items():
            if old is not None:
                flush_copy(paths[name], prepared / 'before' / name)
            if new is None:
                continue
            fresh = prepared / 'after' / name
            fresh.parent.mkdir(parents=True, exist_ok=True)
            with fresh.open('wb') as dest:
                if name == INSTALL_MARKER:
                    dest.write(marker)
                else:
                    payload_name = 'portable-entry.py' if name == 'matchlog-entry.py' else name
                    with archive.open('files/' + payload_name) as source:
                        shutil.copyfileobj(source, dest)
                dest.flush()
                os.fsync(dest.fileno())
            if sha(fresh) != new:
                raise UpdateError(f'升级包中的文件校验失败。\n{name}')
        with (prepared / 'changes.json').open('w', encoding='utf-8') as dest:
            json.dump(changes, dest)
            dest.flush()
            os.fsync(dest.fileno())
        prepared.replace(journal)
        try:
            # Put the new launcher in place before removing the recognized old one.
            for name in sorted(changes, key=lambda name: (name == VERSION_FILE,
                               name == LEGACY_LAUNCHER and changes[name][1] is None,
                               name not in ENTRIES, name)):
                dest = paths[name]
                if changes[name][1] is None:
                    dest.unlink()
                else:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    (journal / 'after' / name).replace(dest)
            retire(journal)
        except OSError:
            restore(root, journal, installed)
            raise


def apply(archive_path, root):
    root = root.resolve(strict=True)
    installed = checked_path(root, INSTALL_MARKER).is_file()
    with ZipFile(archive_path) as archive:
        manifest = json.loads(archive.read('manifest.json'))
        if manifest.get('portable_transition') is True:
            if installed or checked_path(root, DIVETRAIL_INSTALL_MARKER).is_file():
                raise UpdateError('此升级包用于便携版。安装版请运行新版完整安装包。')
            launchers = PORTABLE_LAUNCHERS
        else:
            launchers = {'Apex MatchLog.exe'}
        entry = 'matchlog-entry.py' if installed else 'portable-entry.py'
        if not any(checked_path(root, name).is_file() for name in launchers) or not checked_path(root, entry).is_file():
            raise UpdateError('请把升级包放在便携版程序所在的文件夹里。')
        with update_lock(root, installed):
            return apply_locked(root, archive, manifest, installed)


def apply_locked(root, archive, manifest, installed):
    journal = checked_path(root, JOURNAL)
    if journal.exists():
        restore(root, journal, installed)
    version = manifest['target']
    if not VERSION.fullmatch(version):
        raise UpdateError('升级包的目标版本无效。')
    current = json.loads(checked_path(root, VERSION_FILE).read_text(encoding='utf-8'))['version']
    if current == version:
        if (not installed and manifest.get('portable_transition') is True
                and duplicate_launcher(root, manifest.get('target_launcher'))):
            changes = {LEGACY_LAUNCHER: [manifest['target_launcher'], None]}
            install_changes(root, archive, changes, None, False)
            return f'已是 {version} 版本，已移除重复的旧启动器。'
        return f'已是 {version} 版本。'
    if current not in manifest['versions'] or (installed and current not in manifest['installed']):
        supported = manifest['installed'] if installed else manifest['versions']
        raise UpdateError(f'当前版本 {current} 无法使用此升级包。支持版本：{", ".join(supported)}。')
    for name, expected in manifest['runtime'].items():
        if not re.fullmatch(r'runtime/[A-Za-z0-9_./-]+', name) or '..' in name.split('/'):
            raise UpdateError('升级包的运行环境清单无效。')
        if sha(checked_path(root, name)) != expected:
            raise UpdateError('本地运行环境已损坏或被替换，请使用完整发行包。')
    changes = planned_changes(root, manifest, current)
    marker = None
    if installed:
        if 'portable-entry.py' in changes:
            changes['matchlog-entry.py'] = changes.pop('portable-entry.py')
        marker = (version + '.0').encode('ascii')
        changes[INSTALL_MARKER] = [hashlib.sha256((current + '.0').encode('ascii')).hexdigest(),
                                   hashlib.sha256(marker).hexdigest()]
    validate_changes(changes, installed)
    if VERSION_FILE not in changes or changes[VERSION_FILE][1] is None:
        raise UpdateError('升级包缺少版本文件。')
    install_changes(root, archive, changes, marker, installed)
    return f'已升级到 {version}。'


def duplicate_launcher(root, expected):
    return bool(expected and sha(checked_path(root, PORTABLE_LAUNCHER)) == expected
                and sha(checked_path(root, LEGACY_LAUNCHER)) == expected)


def recognition_asset(name):
    return (name == 'ui/assets/heroes/references/sources.json' or
            (name.endswith('.png') and program_file(name) and
             name.startswith(('ui/assets/heroes/references/', 'ui/assets/ranks/', 'ui/assets/detection/'))))


def planned_changes(root, manifest, current):
    changes = dict(manifest['versions'][current])
    legacy_launchers = manifest.get('legacy_launchers', ())
    if current.startswith('0.') and legacy_launchers and LEGACY_LAUNCHER in changes:
        # An earlier offline update replaced the program files but kept the
        # original launcher. Only accept an exact match from a known release.
        actual = sha(checked_path(root, LEGACY_LAUNCHER))
        if actual and actual in legacy_launchers:
            changes[LEGACY_LAUNCHER] = [actual, changes[LEGACY_LAUNCHER][1]]
    prior = manifest.get('retire_alias', {}).get(current)
    if duplicate_launcher(root, prior):
        changes[LEGACY_LAUNCHER] = [prior, None]
    elif (current in manifest.get('optional_alias', ())
            and checked_path(root, LEGACY_LAUNCHER).exists()):
        # Compatibility with previously produced archives.
        changes[LEGACY_LAUNCHER] = changes[PORTABLE_LAUNCHER]
    # A clean ZIP and an offline-upgraded copy of the same version can differ:
    # the latter may retain recognition templates omitted by the clean ZIP.
    retained = manifest.get('retained_asset_hashes', {})
    for name, (old, new) in list(changes.items()):
        if old is not None or new is None or not (program_file(name) or name in PORTABLE_TRANSITION_FILES):
            continue
        actual = sha(checked_path(root, name))
        if actual == new:
            del changes[name]
        elif actual and recognition_asset(name) and actual in retained.get(name, ()):
            # Journal the actual old bytes so an interrupted upgrade can restore them.
            changes[name] = [actual, new]
    return changes


if __name__ == '__main__':
    try:
        print(apply(Path(sys.argv[1]), Path(sys.argv[2])))
    except UpdateError as error:
        print(error)
        raise SystemExit(1) from None
    except (KeyError, OSError, ValueError) as error:
        print(f'升级未完成。关闭 Apex MatchLog 后可重新运行升级程序。\n{error}')
        raise SystemExit(1) from None
