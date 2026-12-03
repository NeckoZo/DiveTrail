"""Coordinate an approved update without stopping capture during a download."""

import logging
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time

from matchlog.portable_update import PortableUpdateError
from matchlog.release_updates import UpdateDownloadError


SETUP_NAME = re.compile(r'DiveTrail-\d+\.\d+\.\d+-setup-win-x64\.exe\Z', re.ASCII)


def _is_redirected(path):
    return path.is_symlink() or bool(getattr(path.lstat(), 'st_file_attributes', 0)
                                     & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _work_root():
    parent = Path(tempfile.gettempdir()).resolve() / 'DiveTrail-updates'
    parent.mkdir(exist_ok=True)
    if _is_redirected(parent) or not parent.is_dir():
        raise OSError('Invalid update cache directory')
    return parent


def _prune_old_setups(parent):
    # Windows holds a completed setup file open until its process exits. Delete
    # only our own old setup downloads on the next attempt.
    cutoff = time.time() - 86400
    for folder in parent.glob('installed-*'):
        try:
            if _is_redirected(folder) or not folder.is_dir() or folder.stat().st_mtime > cutoff:
                continue
            files = list(folder.iterdir())
            if len(files) == 1 and SETUP_NAME.fullmatch(files[0].name) and not _is_redirected(files[0]):
                files[0].unlink()
                folder.rmdir()
        except OSError:
            continue


class DesktopUpdates:
    def __init__(self, releases, root, current, stop, close_window):
        self._releases = releases
        self._root = root
        self._current = current
        self._stop = stop
        self._close_window = close_window
        self._lock = threading.Lock()
        self._status = {'stage': 'idle'}

    def status(self):
        with self._lock:
            return self._status.copy()

    def _report(self, stage, message='', **progress):
        with self._lock:
            self._status = {'stage': stage, 'message': message, **progress}

    def start(self, edition, version, *, full=False):
        if edition not in ('portable', 'installed') or not isinstance(version, str):
            return {'ok': False, 'message': '此版本请从发布页手动更新。'}
        release = self._releases.check(edition)
        if release.get('version') != version or not release.get('automatic'):
            return {'ok': False, 'message': '该版本暂时无法自动安装，请打开发布页下载。'}
        incremental = bool(release.get('incremental')) and not full
        size = release.get('full_size') if full and release.get('incremental') else release['size']
        if not size:
            return {'ok': False, 'message': '此版本暂未提供可校验的完整包。'}
        with self._lock:
            if self._status['stage'] not in ('idle', 'error') or self._stop.is_set():
                return {'ok': False, 'message': '已有更新任务正在运行。'}
            self._status = {'stage': 'downloading', 'received': 0, 'total': size}
        threading.Thread(target=self._run, args=(edition, version, incremental), daemon=True,
                         name='desktop-update').start()
        return {'ok': True}

    def _progress(self, received, total):
        if self._stop.is_set():
            raise UpdateDownloadError('下载已取消。')
        self._report('downloading', received=received, total=total)

    def _run(self, edition, version, incremental):
        work = None
        handed_off = False
        try:
            from matchlog.windows_capture import apex_running

            parent = _work_root()
            _prune_old_setups(parent)
            work = Path(tempfile.mkdtemp(dir=parent, prefix=f'{edition}-'))
            package = self._releases.download(edition, version, work, self._progress, incremental=incremental)
            if self._stop.is_set():
                return
            self._report('preparing', '正在准备安装文件…')
            if incremental:
                from matchlog.portable_update import prepare_portable_worker, stage_delta_update

                installed = edition == 'installed'
                staged = stage_delta_update(package, work, self._root, self._current, version, installed=installed)
                package.unlink()
                command = prepare_portable_worker(staged, work, self._root, os.getpid(), self._current, version,
                                                  installed=installed)
            elif edition == 'portable':
                from matchlog.portable_update import prepare_portable_worker, stage_portable_update

                staged = stage_portable_update(package, work, version)
                package.unlink()
                command = prepare_portable_worker(staged, work, self._root, os.getpid(), self._current, version)
            else:
                command = [str(package), '--apply-update', str(os.getpid()), self._current, version]

            while not self._stop.is_set() and apex_running():
                self._report('waiting', '下载完成。退出 Apex 后会自动安装。')
                self._stop.wait(2)
            if self._stop.is_set():
                return
            subprocess.Popen(command, cwd=Path(command[0]).parent, close_fds=True,
                             creationflags=subprocess.CREATE_NO_WINDOW)
            handed_off = True
            self._report('installing', '尾迹正在关闭。安装完成后会自动重新打开。')
            self._close_window()
        except (UpdateDownloadError, PortableUpdateError) as error:
            if not self._stop.is_set():
                self._report('error', str(error), **(
                    {'full_fallback': True} if incremental and isinstance(error, PortableUpdateError) else {}))
        except Exception:
            logging.exception('Desktop update preparation failed')
            self._report('error', '无法准备更新，请在软件内重试。')
        finally:
            if work is not None and not handed_off:
                shutil.rmtree(work, ignore_errors=True)
