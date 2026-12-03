import json
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from matchlog import portable_update as updates
from tools.build_delta import build


class DeltaUpdateTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.shared = Random(7).randbytes(64 * 1024)

    def release(self, version, installed):
        edition = 'installed' if installed else 'portable'
        name = f'DiveTrail-{version}-{edition}-win-x64'
        required = (updates.INSTALLED_ENTRY if installed and path == 'portable-entry.py' else path
                    for path in updates.REQUIRED_FILES)
        files = {path: (path + version).encode('ascii') for path in required}
        files.update({'ui/changelog.json': json.dumps({'version': version}).encode('ascii'),
                      'runtime/unchanged.dll': self.shared})
        archive = self.root / (name + '.zip')
        with ZipFile(archive, 'w') as bundle:
            for path, data in files.items():
                bundle.writestr(name + '/' + path, data)
        return archive

    def extract_baseline(self, archive, installed):
        with ZipFile(archive) as bundle:
            bundle.extractall(self.root)
        target = self.root / archive.stem
        if installed:
            (target / updates.INSTALL_MARKER).write_text('1.0.3.0', encoding='ascii')
        return target

    def test_one_direct_delta_for_each_version_and_edition(self):
        runner = self.root / 'runner'
        runner.mkdir()
        for installed in (False, True):
            with self.subTest(installed=installed):
                edition = 'installed' if installed else 'portable'
                baselines = [self.release(version, installed) for version in ('1.0.3', '1.0.7')]
                newest = self.release('1.0.8', installed)
                cross_version, adjacent = build(newest, baselines, edition, self.root)
                self.assertIn('from-1.0.7', adjacent.name)
                self.assertLess(cross_version.stat().st_size, newest.stat().st_size // 10)
                with ZipFile(cross_version) as bundle:
                    self.assertFalse(any(name.endswith('unchanged.dll') for name in bundle.namelist()))
                target = self.extract_baseline(baselines[0], installed)
                data = target / 'portable-data'
                data.mkdir()
                (data / 'saved-records').write_bytes(b'unchanged')
                stage = updates.stage_delta_update(cross_version, self.root, target, '1.0.3', '1.0.8',
                                                   installed=installed)
                updates._apply(target, stage, runner, '1.0.3', '1.0.8', lambda: False, installed)
                self.assertEqual((data / 'saved-records').read_bytes(), b'unchanged')
                self.assertEqual((target / 'runtime/unchanged.dll').read_bytes(), self.shared)
                updates._check_program(target, '1.0.8', installed)

    def test_wrong_base_or_modified_local_file_leaves_program_intact(self):
        base, newest = (self.release(version, False) for version in ('1.0.3', '1.0.8'))
        delta, = build(newest, [base], 'portable', self.root)
        target = self.extract_baseline(base, False)
        with self.assertRaisesRegex(updates.PortableUpdateError, '不匹配'):
            updates.stage_delta_update(delta, self.root, target, '1.0.4', '1.0.8')
        altered = target / 'runtime/unchanged.dll'
        altered.write_bytes(b'x' + self.shared[1:])
        with self.assertRaisesRegex(updates.PortableUpdateError, '已变化'):
            updates.stage_delta_update(delta, self.root, target, '1.0.3', '1.0.8')
        self.assertEqual(updates._read_version(target), '1.0.3')
        self.assertFalse(list(self.root.glob('stage-*')))
