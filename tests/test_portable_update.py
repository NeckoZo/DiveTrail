import json
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZipInfo

from matchlog import portable_update as updates


def program_files(version):
    files = {name: name.encode('ascii') + version.encode('ascii') for name in updates.REQUIRED_FILES}
    files['ui/changelog.json'] = json.dumps({'version': version}).encode('ascii')
    return files


class PortableUpdateTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.work = Path(work.name).resolve()
        self.target = self.work / 'portable with space'
        self.target.mkdir()
        for name, contents in program_files('1.0.0').items():
            destination = self.target / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(contents)
        self.data = self.target / 'portable-data'
        self.data.mkdir()
        (self.data / 'matches.sqlite3').write_bytes(b'keep existing records')
        (self.target / 'my-settings.txt').write_bytes(b'keep local files')
        self.runner = self.work / 'runner'
        self.runner.mkdir()
        (self.runner / 'portable_update.py').write_text('# test worker', encoding='ascii')
        self.archive = self.work / 'update.zip'
        self.prefix = 'DiveTrail-1.0.1-portable-win-x64/'

    def make_archive(self, extra=(), version='1.0.1'):
        with ZipFile(self.archive, 'w') as release:
            for name, contents in (*program_files(version).items(), *extra):
                release.writestr(self.prefix + name if isinstance(name, str) else name, contents)

    def test_upgrade_keeps_existing_profile_and_unknown_files(self):
        self.make_archive()
        stage = updates.stage_portable_update(self.archive, self.work, '1.0.1')
        updates._apply(self.target, stage, self.runner, '1.0.0', '1.0.1', lambda: False)
        self.assertEqual(updates._read_version(self.target), '1.0.1')
        self.assertEqual((self.data / 'matches.sqlite3').read_bytes(), b'keep existing records')
        self.assertEqual((self.target / 'my-settings.txt').read_bytes(), b'keep local files')
        self.assertFalse((self.target / updates.JOURNAL).exists())

    def test_rejects_unsafe_archive_entries_before_writing_anything(self):
        link = ZipInfo(self.prefix + 'ui/a.png')
        link.create_system = 3
        link.external_attr = stat.S_IFLNK << 16
        for name in ('../escape.exe', 'ui/sneak:stream', 'ui/COM1.txt', 'ui/Index.html',
                     'ui/folder/../../a.png', 'ui/dot. /a.png', 'portable-data/settings', link):
            with self.subTest(name=name):
                self.make_archive([(name, b'test')])
                with self.assertRaises(updates.PortableUpdateError):
                    updates.stage_portable_update(self.archive, self.work, '1.0.1')
                self.assertFalse(list(self.work.glob('stage-*')))

    def test_rejects_wrong_version_without_leaving_staged_files(self):
        self.make_archive(version='1.0.2')
        with self.assertRaises(updates.PortableUpdateError):
            updates.stage_portable_update(self.archive, self.work, '1.0.1')
        self.assertFalse(list(self.work.glob('stage-*')))

    def test_interrupted_directory_swap_can_restore_from_its_journal(self):
        class PowerLoss(BaseException):
            pass

        self.make_archive()
        stage = updates.stage_portable_update(self.archive, self.work, '1.0.1')
        real_move = updates._move

        def interrupt_after_runtime_is_moved(source, destination):
            real_move(source, destination)
            if source == self.target / 'runtime':
                raise PowerLoss

        with patch.object(updates, '_move', side_effect=interrupt_after_runtime_is_moved):
            with self.assertRaises(PowerLoss):
                updates._apply(self.target, stage, self.runner, '1.0.0', '1.0.1', lambda: False)
        journal = self.target / updates.JOURNAL
        self.assertTrue((self.target / 'DiveTrail.exe').exists())
        self.assertFalse((self.target / 'runtime').exists())
        self.assertFalse((journal / updates.COMPLETE).exists())
        updates._restore(self.target, journal)
        updates._check_program(self.target, '1.0.0')
        self.assertEqual((self.data / 'matches.sqlite3').read_bytes(), b'keep existing records')
        self.assertTrue((journal / updates.COMPLETE).exists())

    def test_apex_starting_before_swap_leaves_old_program(self):
        self.make_archive()
        stage = updates.stage_portable_update(self.archive, self.work, '1.0.1')
        running = iter((False, True))
        with self.assertRaisesRegex(updates.PortableUpdateError, 'Apex 已启动'):
            updates._apply(self.target, stage, self.runner, '1.0.0', '1.0.1', lambda: next(running))
        updates._check_program(self.target, '1.0.0')
        self.assertEqual((self.data / 'matches.sqlite3').read_bytes(), b'keep existing records')
