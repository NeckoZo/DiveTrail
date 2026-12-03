"""Apply a verified staged release and recover interrupted program replacements."""

import argparse
from contextlib import contextmanager
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from uuid import uuid4
from zipfile import BadZipFile, ZipFile, ZipInfo


JOURNAL = '.divetrail-update'
COMPLETE = 'complete'
RECOVERY = 'runner'
PROGRAM_DIRS = ('runtime', 'matchlog', 'ui')
PROGRAM_FILES = (
    'app.py', 'portable-entry.py', 'CHANGELOG.md', 'LICENSE', 'THIRD_PARTY_NOTICES.md',
    'PRIVACY.md', 'README.md', 'DiveTrail.exe',
)
PROGRAM_ITEMS = (*PROGRAM_DIRS, *PROGRAM_FILES)
INSTALL_MARKER = '.divetrail-install'
INSTALLED_ENTRY = 'matchlog-entry.py'
REQUIRED_FILES = (
    'app.py', 'portable-entry.py', 'DiveTrail.exe', 'ui/index.html', 'ui/changelog.json',
    'runtime/pythonw.exe', 'matchlog/__init__.py',
)
VERSION = re.compile(r'[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}\Z')
DEVICES = {'CON', 'PRN', 'AUX', 'NUL', 'CONIN$', 'CONOUT$'} | {
    f'{prefix}{number}' for prefix in ('COM', 'LPT') for number in '123456789¹²³'
}
MAX_ENTRIES = 8_000
MAX_EXTRACTED = 768 * 1024 * 1024
DELTA_MANIFEST = 'manifest.json'
MAX_DELTA_MANIFEST = 2 * 1024 * 1024


class PortableUpdateError(RuntimeError):
    """The verified release cannot be applied to the current program folder."""


def _program_items(installed):
    if not installed:
        return PROGRAM_ITEMS
    return tuple(name for name in PROGRAM_ITEMS if name != 'portable-entry.py') + (INSTALLED_ENTRY, INSTALL_MARKER)


def _no_redirect(path):
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(metadata.st_mode) or getattr(metadata, 'st_file_attributes', 0) & 0x400:
        raise PortableUpdateError('更新目录中存在指向其他位置的链接。')
    return True


def _check_tree(root):
    if not _no_redirect(root):
        return
    for directory, dirs, files in os.walk(root):
        for name in (*dirs, *files):
            _no_redirect(Path(directory) / name)


def _directory(path):
    path = Path(path).absolute()
    if not _no_redirect(path) or not path.is_dir() or path.resolve(strict=True) != path:
        raise PortableUpdateError('无法验证便携版更新目录。')
    return path


def _valid_component(name):
    return (bool(name) and len(name) <= 240 and name not in {'.', '..'}
            and not name.endswith((' ', '.')) and name.split('.', 1)[0].rstrip().upper() not in DEVICES
            and not any(ord(char) < 32 or char in '\\<>:"|?*' for char in name))


def _archive_items(bundle, prefix, *, installed=False, entries=None):
    entries = bundle.infolist() if entries is None else entries
    if not entries or len(entries) > MAX_ENTRIES or sum(item.file_size for item in entries) > MAX_EXTRACTED:
        raise PortableUpdateError('便携更新包大小或文件数量异常。')
    paths = {}
    seen = set()
    selected = []
    allowed_files = set(_program_items(installed)) - {INSTALL_MARKER}
    for entry in entries:
        raw = entry.orig_filename
        parts = raw.rstrip('/').split('/')
        directory = entry.is_dir()
        mode = stat.S_IFMT(entry.external_attr >> 16)
        if (entry.filename != raw or raw.endswith('//') or len(raw) > 500
                or not all(_valid_component(part) for part in parts) or parts[0] != prefix
                or mode not in {0, stat.S_IFDIR if directory else stat.S_IFREG}
                or entry.external_attr & 0x400 or entry.flag_bits & 1):
            raise PortableUpdateError('便携更新包含有无效的文件路径。')
        if len(parts) == 1:
            if not directory or raw in seen:
                raise PortableUpdateError('便携更新包的主目录无效。')
            seen.add(raw)
            continue
        relative = parts[1:]
        parent = relative[0]
        if parent not in PROGRAM_DIRS and not (
                parent in allowed_files and len(relative) == 1 and not directory):
            raise PortableUpdateError('便携更新包含有非程序文件。')
        if parent in PROGRAM_DIRS and len(relative) == 1 and not directory:
            raise PortableUpdateError('便携更新包缺少程序目录。')
        for index in range(1, len(relative) + 1):
            label = '/'.join(relative[:index])
            key = label.casefold()
            folder = index < len(relative) or directory
            if paths.setdefault(key, (label, folder)) != (label, folder):
                raise PortableUpdateError('便携更新包含有重叠的文件路径。')
        if key in seen:
            raise PortableUpdateError('便携更新包含有重复的文件路径。')
        seen.add(key)
        if not directory:
            selected.append((entry, relative))
    return selected


def _read_version(root):
    path = root / 'ui/changelog.json'
    if not _no_redirect(root / 'ui') or not _no_redirect(path) or path.stat().st_size > 1024 * 1024:
        raise PortableUpdateError('无法读取便携版版本。')
    contents = json.loads(path.read_text(encoding='utf-8'))
    value = contents.get('version') if isinstance(contents, dict) else None
    if not isinstance(value, str) or not VERSION.fullmatch(value):
        raise PortableUpdateError('无法验证便携版版本。')
    return value


def _check_program(root, version, installed=False):
    if not all(_no_redirect(root / name) and (root / name).is_dir() for name in PROGRAM_DIRS):
        raise PortableUpdateError('便携更新包缺少程序目录。')
    for name in REQUIRED_FILES:
        if installed and name == 'portable-entry.py':
            name = INSTALLED_ENTRY
        path = root / name
        if not _no_redirect(path) or not path.is_file() or not path.stat().st_size:
            raise PortableUpdateError('便携更新包缺少运行所需文件。')
    if _read_version(root) != version:
        raise PortableUpdateError('便携更新包的版本与发布版本不一致。')
    if installed:
        marker = root / INSTALL_MARKER
        if (not _no_redirect(marker) or not marker.is_file() or marker.stat().st_size > 40
                or marker.read_text(encoding='utf-8').strip() != version + '.0'):
            raise PortableUpdateError('尾迹的安装版本标记不一致。')


def stage_portable_update(archive, work, version):
    """Validate then extract the official portable ZIP into a new private folder."""
    if not isinstance(version, str) or not VERSION.fullmatch(version):
        raise PortableUpdateError('更新版本无效。')
    work = _directory(work)
    prefix = f'DiveTrail-{version}-portable-win-x64'
    with ZipFile(archive) as bundle:
        items = _archive_items(bundle, prefix)
        stage = Path(tempfile.mkdtemp(prefix='stage-', dir=work))
        try:
            for entry, relative in items:
                path = stage.joinpath(*relative)
                path.parent.mkdir(parents=True, exist_ok=True)
                with bundle.open(entry) as source, path.open('xb') as dest:
                    shutil.copyfileobj(source, dest)
            _check_program(stage, version)
            return stage
        except BaseException:
            shutil.rmtree(stage)
            raise


def _copy_reused_file(source, destination, size, digest):
    for parent in (*reversed(source.parents), source):
        _no_redirect(parent)
    if not source.is_file() or source.stat().st_size != size:
        raise PortableUpdateError('本机程序文件已变化，无法使用增量包。')
    with source.open('rb') as stream, destination.open('xb') as output:
        shutil.copyfileobj(stream, output)
    with destination.open('rb') as output:
        if hashlib.file_digest(output, 'sha256').hexdigest() != digest:
            raise PortableUpdateError('本机程序文件已变化，无法使用增量包。')


def _delta_inventory(bundle, prefix, current, version, installed):
    members = bundle.infolist()
    manifests = [entry for entry in members if entry.orig_filename == DELTA_MANIFEST]
    if len(manifests) != 1 or not 0 < manifests[0].file_size <= MAX_DELTA_MANIFEST:
        raise PortableUpdateError('增量包清单无效。')
    manifest = json.loads(bundle.read(manifests[0]))
    edition = 'installed' if installed else 'portable'
    if (not isinstance(manifest, dict) or manifest.get('format') != 1
            or (manifest.get('from'), manifest.get('to'), manifest.get('edition')) != (current, version, edition)
            or not isinstance(manifest.get('reuse'), dict) or len(manifest['reuse']) > MAX_ENTRIES):
        raise PortableUpdateError('增量包与当前版本不匹配。')
    files = [entry for entry in members if entry is not manifests[0]]
    reused = {}
    for name, value in manifest['reuse'].items():
        if (not isinstance(value, list) or len(value) != 2 or type(value[0]) is not int
                or not 0 <= value[0] <= MAX_EXTRACTED or not isinstance(value[1], str)
                or not re.fullmatch(r'[0-9a-f]{64}', value[1])):
            raise PortableUpdateError('增量包清单无效。')
        item = ZipInfo(prefix + '/' + name)
        if item.is_dir():
            raise PortableUpdateError('增量包清单无效。')
        item.file_size = value[0]
        files.append(item)
        reused[item] = value
    return _archive_items(bundle, prefix, installed=installed, entries=files), reused


def stage_delta_update(archive, work, target, current, version, *, installed=False):
    """Build a complete staging tree from one delta and verified local files."""
    root = _check_target(target, installed)
    stage = Path(tempfile.mkdtemp(prefix='stage-', dir=_directory(work)))
    edition = 'installed' if installed else 'portable'
    prefix = f'DiveTrail-{version}-{edition}-win-x64'
    try:
        with ZipFile(archive) as bundle:
            items, reused = _delta_inventory(bundle, prefix, current, version, installed)
            for entry, relative in items:
                path = stage.joinpath(*relative)
                path.parent.mkdir(parents=True, exist_ok=True)
                if entry in reused:
                    _copy_reused_file(root.joinpath(*relative), path, *reused[entry])
                else:
                    with bundle.open(entry) as source, path.open('xb') as destination:
                        shutil.copyfileobj(source, destination)
        if installed:
            (stage / INSTALL_MARKER).write_text(version + '.0', encoding='ascii')
        _check_program(stage, version, installed)
        return stage
    except (ValueError, BadZipFile, RuntimeError) as error:
        shutil.rmtree(stage, ignore_errors=True)
        if isinstance(error, PortableUpdateError):
            raise
        raise PortableUpdateError('无法校验增量包。') from error
    except OSError:
        shutil.rmtree(stage, ignore_errors=True)
        raise


def _create_runner(runtime, runner):
    runner.mkdir()
    for child in runtime.iterdir():
        if child.name not in {'python.exe', 'pythonw.exe'} and child.suffix.lower() not in {'.dll', '.zip', '.pyd'}:
            continue
        if _no_redirect(child) and child.is_file():
            shutil.copyfile(child, runner / child.name)
    if not (runner / 'pythonw.exe').is_file():
        raise PortableUpdateError('便携版更新程序缺少独立运行环境。')
    path_files = sorted(runtime.glob('python[0-9]*._pth'))
    if len(path_files) != 1:
        raise PortableUpdateError('无法复制便携版的运行环境。')
    path_file = path_files[0]
    standard_library = path_file.stem + '.zip'
    if not (runner / standard_library).is_file():
        raise PortableUpdateError('便携版更新程序缺少独立运行环境。')
    (runner / path_file.name).write_text(f'{standard_library}\n.\n', encoding='ascii')
    for name in ('portable_update.py', 'windows_capture.py'):
        shutil.copy2(Path(__file__).with_name(name), runner / name)


def _check_target(target, installed=False):
    target = _directory(target)
    if (_no_redirect(target / INSTALL_MARKER) != installed
            or any(_no_redirect(target / marker) for marker in ('.apex-matchlog-install', '.matchlog-update-journal'))):
        raise PortableUpdateError('当前程序目录与更新包类型不匹配。')
    return target


def prepare_portable_worker(staged, work, target, pid, current, version, *, installed=False):
    """Create an independent, trusted runner to execute after the old app exits."""
    target, staged, work = _check_target(target, installed), _directory(staged), _directory(work)
    if staged.parent != work or work.is_relative_to(target):
        raise PortableUpdateError('便携更新的临时目录必须位于程序目录之外。')
    _check_program(target, current, installed)
    _check_program(staged, version, installed)
    runner = work / RECOVERY
    _create_runner(target / 'runtime', runner)
    return [str(runner / 'pythonw.exe'), '-I', '-B', str(runner / 'portable_update.py'),
            'apply', str(target), str(pid), str(staged), current, version,
            *(['--installed'] if installed else [])]


def _move(source, destination):
    """Rename on the same volume, replacing files and committing each operation."""
    if os.name != 'nt':
        source.replace(destination)
        return
    from ctypes import wintypes

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    move = kernel.MoveFileExW
    move.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD)
    move.restype = wintypes.BOOL
    if not move(str(source), str(destination), 0x8 | 0x1):  # WRITE_THROUGH | REPLACE_EXISTING
        raise ctypes.WinError(ctypes.get_last_error())


def _write(path, content):
    temporary = path.with_name(path.name + '.tmp')
    with temporary.open('xb') as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())
    _move(temporary, path)


def _backup_file(source, destination):
    temporary = destination.with_name(destination.name + '.tmp')
    with source.open('rb') as read, temporary.open('xb') as write:
        shutil.copyfileobj(read, write)
        write.flush()
        os.fsync(write.fileno())
    _move(temporary, destination)


def _retire(root, journal):
    retired = root / f'.divetrail-retired-{uuid4().hex}'
    _move(journal, retired)
    shutil.rmtree(retired, ignore_errors=True)


def _prepare_journal(root, stage, runner, installed=False):
    """Place all replacements and recovery files on the program's own volume."""
    journal = root / JOURNAL
    if _no_redirect(journal):
        if not _no_redirect(journal / COMPLETE):
            raise PortableUpdateError('请先恢复上次中断的更新。')
        _check_tree(journal)
        _retire(root, journal)
    prepared = Path(tempfile.mkdtemp(prefix='.divetrail-preparing-', dir=root))
    try:
        changes = {}
        for name in _program_items(installed):
            destination = root / name
            replacement = stage / name
            if not _no_redirect(replacement):
                continue
            exists = _no_redirect(destination)
            if exists and destination.is_dir() != (name in PROGRAM_DIRS):
                raise PortableUpdateError('程序目录的文件结构与便携版不一致。')
            if exists and name in PROGRAM_DIRS:
                _check_tree(destination)
            changes[name] = exists
        _check_tree(stage)
        _check_tree(runner)
        if stage.stat().st_dev == root.stat().st_dev:
            _move(stage, prepared / 'new')
        else:
            shutil.copytree(stage, prepared / 'new')
        shutil.copytree(runner, prepared / RECOVERY)
        # A recoverable journal must not refer to contents still waiting in the
        # filesystem cache when the computer loses power during the replacement.
        for path in prepared.rglob('*'):
            if path.is_file():
                with path.open('r+b') as stream:
                    os.fsync(stream.fileno())
        (prepared / 'before').mkdir()
        (prepared / 'rejected').mkdir()
        _write(prepared / 'plan.json', json.dumps(changes).encode('ascii'))
        _move(prepared, journal)
        return journal, changes
    finally:
        if prepared.exists():
            shutil.rmtree(prepared, ignore_errors=True)


def _finish(journal):
    temporary = journal / (COMPLETE + '.tmp')
    if _no_redirect(temporary):
        temporary.unlink()
    _write(journal / COMPLETE, b'1')


def _restore(root, journal, installed=False):
    _check_tree(journal)
    if not _no_redirect(journal / 'plan.json') or not all(
            (journal / name).is_dir() for name in ('before', 'rejected')):
        raise PortableUpdateError('更新恢复记录不完整。')
    changes = json.loads((journal / 'plan.json').read_text(encoding='utf-8'))
    items = _program_items(installed)
    if not isinstance(changes, dict) or any(name not in items or type(existed) is not bool
                                            for name, existed in changes.items()):
        raise PortableUpdateError('更新恢复记录无效。')
    for name in reversed(items):
        if name not in changes:
            continue
        destination, backup = root / name, journal / 'before' / name
        present = _no_redirect(destination)
        if _no_redirect(backup):
            if present and name in PROGRAM_DIRS:
                _move(destination, journal / 'rejected' / name)
            _move(backup, destination)
        elif not changes[name] and present:
            _move(destination, journal / 'rejected' / name)
    _finish(journal)


def _replace_program(root, journal, changes, version, installed=False):
    for name in _program_items(installed):
        if name not in changes:
            continue
        destination, backup = root / name, journal / 'before' / name
        if changes[name]:
            if name in PROGRAM_DIRS:
                _move(destination, backup)
            else:
                _backup_file(destination, backup)
        _move(journal / 'new' / name, destination)
    _check_program(root, version, installed)
    _finish(journal)


def _apply(root, stage, runner, current, version, apex_running, installed=False):
    _check_program(root, current, installed)
    _check_program(stage, version, installed)
    if not VERSION.fullmatch(current) or not VERSION.fullmatch(version) or (
            tuple(map(int, version.split('.'))) <= tuple(map(int, current.split('.')))):
        raise PortableUpdateError('便携更新必须比现有版本更新。')
    if apex_running():
        raise PortableUpdateError('Apex 已启动，已延后安装。')
    journal, changes = _prepare_journal(root, stage, runner, installed)
    try:
        if apex_running():
            raise PortableUpdateError('Apex 已启动，已延后安装。')
        _replace_program(root, journal, changes, version, installed)
    except Exception:
        _restore(root, journal, installed)
        raise
    finally:
        if (journal / COMPLETE).is_file():
            try:
                _retire(root, journal)
            except OSError:
                pass


def _wait_parent(pid):
    from ctypes import wintypes

    if pid <= 0 or pid == os.getpid():
        raise PortableUpdateError('需要等待退出的程序无效。')
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    handle = kernel.OpenProcess(0x100000, False, pid)  # SYNCHRONIZE
    if not handle:
        if ctypes.get_last_error() == 87:  # Process already exited.
            return
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if kernel.WaitForSingleObject(handle, 45_000) != 0:
            raise PortableUpdateError('尾迹仍在运行，请完全退出后再试。')
    finally:
        kernel.CloseHandle(handle)


@contextmanager
def _lock(root, installed=False):
    from ctypes import wintypes

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    key = hashlib.sha256(str(root).casefold().encode()).hexdigest()[:12]
    name = r'Local\AftermatchDesktop' if installed else f'Local\\MatchLogPortable-{key}'
    handle = kernel.CreateMutexW(None, False, name)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if ctypes.get_last_error() == 183:
            raise PortableUpdateError('尾迹正在运行或更新，请稍后再试。')
        yield
    finally:
        kernel.CloseHandle(handle)


def _restart(root):
    launcher = root / 'DiveTrail.exe'
    journal = root / JOURNAL
    if (_no_redirect(launcher) and launcher.is_file() and (
            not _no_redirect(journal) or _no_redirect(journal / COMPLETE))):
        subprocess.Popen([str(launcher)], cwd=root, creationflags=subprocess.CREATE_NO_WINDOW)


def _message(message):
    ctypes.windll.user32.MessageBoxW(None, message, 'DiveTrail · 尾迹', 0x10)


def _clean_stage(stage):
    if stage is None:
        return
    work = Path(__file__).resolve().parents[1]
    if stage.parent == work and stage.name.startswith('stage-') and _no_redirect(stage):
        _check_tree(stage)
        shutil.rmtree(stage, ignore_errors=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['apply', 'recover'])
    parser.add_argument('root', type=Path)
    parser.add_argument('parent', type=int)
    parser.add_argument('stage', type=Path, nargs='?')
    parser.add_argument('current', nargs='?')
    parser.add_argument('version', nargs='?')
    parser.add_argument('--installed', action='store_true')
    args = parser.parse_args()
    can_restart = False
    try:
        root = _check_target(args.root, args.installed)
        _wait_parent(args.parent)
        with _lock(root, args.installed):
            try:
                if args.action == 'recover':
                    journal = root / JOURNAL
                    if _no_redirect(journal) and not _no_redirect(journal / COMPLETE):
                        _restore(root, journal, args.installed)
                    for name in ('before', 'new', 'rejected'):
                        path = journal / name
                        if _no_redirect(path):
                            shutil.rmtree(path, ignore_errors=True)
                else:
                    from windows_capture import apex_running

                    _apply(root, _directory(args.stage), Path(__file__).resolve().parent,
                           args.current, args.version, apex_running, args.installed)
            finally:
                journal = root / JOURNAL
                can_restart = not _no_redirect(journal) or _no_redirect(journal / COMPLETE)
    except (OSError, TypeError, ValueError, PortableUpdateError) as error:
        message = str(error) if isinstance(error, PortableUpdateError) else '便携版更新未能完成。'
        if can_restart:
            _restart(root)
        else:
            message += '\n稍后打开尾迹可重试。'
        _message(message)
        return 1
    finally:
        if args.action == 'apply':
            try:
                _clean_stage(args.stage)
            except (OSError, PortableUpdateError):
                pass
    _restart(root)
    return 0


if __name__ == '__main__':
    sys.exit(main())
