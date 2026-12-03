from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from matchlog.desktop_updates import DesktopUpdates
from matchlog.release_updates import UpdateDownloadError


CURRENT = '1.0.1'
NEWEST = '1.0.2'


class DesktopUpdateTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        scratch = Path(tmp.name).resolve()
        self.root = scratch / 'DiveTrail'
        self.root.mkdir()
        self.cache = scratch / 'updates'
        self.cache.mkdir()
        self.stop = threading.Event()
        self.tick = threading.Event()
        self.waiting = threading.Event()
        self.workers = []
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.addCleanup(self.finish_workers)

        self.apex_running = Mock(return_value=False)
        self.stack.enter_context(patch.dict(sys.modules, {
            'matchlog.windows_capture': SimpleNamespace(apex_running=self.apex_running),
        }))
        self.stack.enter_context(patch('matchlog.desktop_updates._work_root', return_value=self.cache))
        self.stack.enter_context(patch('matchlog.desktop_updates.threading', SimpleNamespace(
            Lock=threading.Lock, Thread=self.track_worker,
        )))
        self.stack.enter_context(patch('matchlog.desktop_updates.subprocess.CREATE_NO_WINDOW', 0x08000000, create=True))
        self.launch = self.stack.enter_context(patch('matchlog.desktop_updates.subprocess.Popen'))
        self.close_window = Mock()
        self.releases = Mock()
        self.releases.check.return_value = {'version': NEWEST, 'automatic': True, 'size': 9}
        self.releases.download.side_effect = self.download_fixture
        stop = SimpleNamespace(is_set=self.stop.is_set, wait=self.wait_until_tick)
        self.updates = DesktopUpdates(self.releases, self.root, CURRENT, stop, self.close_window)

    def track_worker(self, *args, **kwargs):
        worker = threading.Thread(*args, **kwargs)
        self.workers.append(worker)
        return worker

    def wait_until_tick(self, _interval):
        self.waiting.set()
        self.tick.wait(5)
        return self.stop.is_set()

    def finish_workers(self):
        self.stop.set()
        self.tick.set()
        self.join_workers()

    def join_workers(self):
        for worker in self.workers:
            worker.join(5)
            self.assertFalse(worker.is_alive(), 'update worker did not finish')

    def download_fixture(self, edition, version, work, progress, *, incremental=False):
        suffix = 'setup-win-x64.exe' if edition == 'installed' and not incremental else 'portable-win-x64.zip'
        output = work / f'DiveTrail-{version}-{suffix}'
        output.write_bytes(b'test data')
        progress(4, 9)
        self.observed_progress = self.updates.status()
        progress(9, 9)
        return output

    def test_approved_install_waits_for_apex_and_prevents_a_second_handoff(self):
        self.apex_running.return_value = True
        self.assertEqual(self.updates.start('installed', NEWEST), {'ok': True})
        self.assertTrue(self.waiting.wait(5), 'update never reached the game wait')
        self.assertEqual(self.observed_progress, {'stage': 'downloading', 'message': '', 'received': 4, 'total': 9})
        self.assertEqual(self.updates.status()['stage'], 'waiting')
        self.assertFalse(self.updates.start('installed', NEWEST)['ok'])
        self.launch.assert_not_called()
        self.close_window.assert_not_called()

        self.apex_running.return_value = False
        self.tick.set()
        self.join_workers()
        self.assertEqual(self.updates.status()['stage'], 'installing')
        self.releases.download.assert_called_once()
        self.launch.assert_called_once()
        command = self.launch.call_args.args[0]
        package = Path(command[0])
        self.assertTrue(package.is_relative_to(self.cache))
        self.assertEqual(package.read_bytes(), b'test data')
        self.assertEqual(self.launch.call_args.kwargs['cwd'], package.parent)
        self.assertEqual(command[1:], ['--apply-update', str(os.getpid()), CURRENT, NEWEST])
        self.close_window.assert_called_once_with()

    def test_failed_download_leaves_recorder_open_and_can_retry(self):
        def interrupted(_edition, _version, work, progress, *, incremental=False):
            (work / 'package.part').write_bytes(b'partial')
            progress(7, 9)
            raise UpdateDownloadError('下载中断')

        self.releases.download.side_effect = interrupted
        self.assertTrue(self.updates.start('installed', NEWEST)['ok'])
        self.join_workers()
        self.assertEqual(self.updates.status(), {'stage': 'error', 'message': '下载中断'})
        self.assertEqual(list(self.cache.iterdir()), [])
        self.launch.assert_not_called()
        self.close_window.assert_not_called()

        self.releases.download.side_effect = self.download_fixture
        self.assertTrue(self.updates.start('installed', NEWEST)['ok'])
        self.join_workers()
        self.launch.assert_called_once()
        self.close_window.assert_called_once_with()

    def test_simultaneous_approvals_start_only_one_download(self):
        checks = threading.Barrier(2)
        release = self.releases.check.return_value

        def check(_edition):
            checks.wait(timeout=5)
            return release

        self.releases.check.side_effect = check
        with ThreadPoolExecutor(max_workers=2) as pool:
            clicks = [pool.submit(self.updates.start, 'installed', NEWEST) for _ in range(2)]
            approvals = [click.result(timeout=5)['ok'] for click in clicks]
        self.assertCountEqual(approvals, [True, False])
        self.join_workers()
        self.releases.download.assert_called_once()
        self.launch.assert_called_once()

    def test_failed_worker_launch_leaves_recorder_open_and_cleans_staging(self):
        self.launch.side_effect = OSError('installer could not be started')
        with self.assertLogs(level='ERROR'):
            self.assertTrue(self.updates.start('installed', NEWEST)['ok'])
            self.join_workers()
        self.assertEqual(self.updates.status()['stage'], 'error')
        self.assertEqual(list(self.cache.iterdir()), [])
        self.close_window.assert_not_called()

    def test_closing_recorder_while_waiting_cancels_update_and_cleans_staging(self):
        self.apex_running.return_value = True
        self.assertTrue(self.updates.start('installed', NEWEST)['ok'])
        self.assertTrue(self.waiting.wait(5), 'update never reached the game wait')
        self.stop.set()
        self.tick.set()
        self.join_workers()
        self.assertEqual(list(self.cache.iterdir()), [])
        self.launch.assert_not_called()
        self.close_window.assert_not_called()

    def test_portable_handoff_uses_staged_worker_instead_of_running_runtime(self):
        def stage(package, work, version):
            self.assertEqual(package.read_bytes(), b'test data')
            self.assertEqual(version, NEWEST)
            return work / 'replacement'

        def prepare(staged, work, root, pid, current, version):
            self.assertEqual(staged, work / 'replacement')
            self.assertFalse(list(work.glob('*.zip')))
            self.assertEqual(root, self.root)
            self.assertEqual((pid, current, version), (os.getpid(), CURRENT, NEWEST))
            return [str(work / 'runner' / 'pythonw.exe'), str(work / 'portable_update.py')]

        with patch('matchlog.portable_update.stage_portable_update', side_effect=stage), patch(
            'matchlog.portable_update.prepare_portable_worker', side_effect=prepare,
        ):
            self.assertTrue(self.updates.start('portable', NEWEST)['ok'])
            self.join_workers()
        self.launch.assert_called_once()
        worker = Path(self.launch.call_args.args[0][0])
        self.assertTrue(worker.is_relative_to(self.cache))
        self.assertFalse(worker.is_relative_to(self.root))
        self.close_window.assert_called_once_with()

    def test_bad_delta_never_silently_downloads_the_full_package(self):
        from matchlog.portable_update import PortableUpdateError

        self.releases.check.return_value.update(incremental=True, full_size=20)
        with patch('matchlog.portable_update.stage_delta_update',
                   side_effect=PortableUpdateError('local base has changed')) as stage:
            self.assertTrue(self.updates.start('installed', NEWEST)['ok'])
            self.join_workers()
        self.assertEqual(stage.call_args.kwargs, {'installed': True})
        self.assertEqual(self.releases.download.call_args.kwargs, {'incremental': True})
        self.assertEqual(self.releases.download.call_count, 1)
        self.assertTrue(self.updates.status()['full_fallback'])
        self.close_window.assert_not_called()
        self.launch.assert_not_called()
