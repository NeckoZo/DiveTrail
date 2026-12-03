import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, call

import requests

from matchlog.release_updates import MAX_ASSET_SIZE, NOTES_LIMIT, RELEASE_API, RELEASES, ReleaseUpdates, UpdateDownloadError


def response(tag='v1.10.0', http=200, **fields):
    result = Mock(status_code=http)
    result.json.return_value = {'tag_name': tag, **fields}
    return result


def asset(suffix='portable-win-x64.zip', payload=b'test data', **fields):
    name = f'DiveTrail-1.10.0-{suffix}'
    return {'name': name, 'browser_download_url': f'{RELEASES}/download/v1.10.0/{name}',
            'state': 'uploaded', 'size': len(payload), 'digest': 'sha256:' + hashlib.sha256(payload).hexdigest(),
            **fields}


def stream_response(status=200, chunks=(), headers=None):
    result = Mock(status_code=status, headers=headers or {})
    result.iter_content.return_value = iter(chunks)
    context = Mock()
    context.__enter__ = Mock(return_value=result)
    context.__exit__ = Mock(return_value=False)
    return context


class ReleaseUpdatesTests(unittest.TestCase):
    def test_delta_selection_matches_edition_and_exact_source_version(self):
        from matchlog.release_updates import delta_name

        assets = [
            asset(payload=b'full portable'),
            asset('setup-win-x64.exe', payload=b'full installed'),
            asset('from-1.0.0-portable-delta-win-x64.zip', payload=b'delta'),
            asset('from-1.9.9-installed-delta-win-x64.zip', payload=b'wrong baseline'),
        ]
        release = response(draft=False, prerelease=False, assets=assets)
        get = Mock(side_effect=[release, stream_response(chunks=(b'delta',))])
        updater = ReleaseUpdates('1.0.0', get=get)
        self.assertTrue(updater.check('portable')['incremental'])
        self.assertEqual(updater.check('portable')['size'], 5)
        self.assertNotIn('incremental', updater.check('installed'))
        with TemporaryDirectory() as work:
            name = updater.download('portable', '1.10.0', work, incremental=True).name
            self.assertEqual(name, delta_name('1.10.0', '1.0.0', 'portable'))
            with self.assertRaises(UpdateDownloadError):
                updater.download('installed', '1.10.0', work, incremental=True)

    def test_newer_release_notifies_and_cache_isolated(self):
        now = Mock(return_value=100)
        get = Mock(return_value=response())
        updater = ReleaseUpdates('1.9.9', get=get, clock=now)

        result = updater.check()
        self.assertEqual(result, {'status': 'available', 'version': '1.10.0'})
        result['status'] = 'modified'
        now.return_value = 3699
        self.assertEqual(updater.check()['status'], 'available')
        get.assert_called_once_with(
            RELEASE_API, timeout=(2, 4), allow_redirects=False,
            headers={'Accept': 'application/vnd.github+json', 'User-Agent': 'DiveTrail'},
        )

        now.return_value = 3700
        get.return_value = response('v1.9.9')
        self.assertEqual(updater.check(), {'status': 'current', 'version': '1.9.9'})
        self.assertEqual(get.call_count, 2)

    def test_invalid_and_unpublished_versions_do_not_notify(self):
        for entry in (
            response('v1.10.0-rc1'), response('1.10.0\n'),
            response(draft=True), response(prerelease=True),
            response(http=404), response(http=302),
        ):
            with self.subTest(response=entry):
                self.assertEqual(ReleaseUpdates('1.9.9', get=Mock(return_value=entry)).check(),
                                 {'status': 'unavailable'})

    def test_timeout_does_not_block_startup_and_retries_after_short_cache(self):
        now = Mock(return_value=100)
        get = Mock(side_effect=[requests.Timeout(), response('v1.0.0')])
        updater = ReleaseUpdates('1.0.1', get=get, clock=now)

        self.assertEqual(updater.check(), {'status': 'unavailable'})
        now.return_value = 699
        self.assertEqual(updater.check(), {'status': 'unavailable'})
        get.assert_called_once()
        now.return_value = 700
        self.assertEqual(updater.check(), {'status': 'current', 'version': '1.0.0'})
        self.assertEqual(get.call_count, 2)

    def test_automatic_selects_matching_edition_and_caps_notes(self):
        release = response(draft=False, prerelease=False, body='  ' + '新版功能' * 800 + '\n', assets=[
            asset(payload=b'zip'), asset('setup-win-x64.exe', payload=b'exe payload'),
        ])
        updater = ReleaseUpdates('1.0.0', get=Mock(return_value=release))
        portable = updater.check('portable')
        self.assertTrue(portable['automatic'])
        self.assertEqual(portable['size'], 3)
        self.assertEqual(len(portable['notes']), NOTES_LIMIT)
        self.assertTrue(portable['notes'].endswith('…'))
        self.assertEqual(updater.check('installed')['size'], 11)
        self.assertFalse(updater.check('source')['automatic'])

    def test_wrong_missing_or_ambiguous_asset_remains_manual(self):
        for assets in (
            [asset(digest=None)], [asset(digest='md5:' + '1' * 32)], [asset(state='new')],
            [asset(browser_download_url='https://example.com/portable.zip')],
            [asset(size=True)], [asset(size=MAX_ASSET_SIZE + 1)], [asset(), asset()],
            [asset('setup-win-x64.exe')], None,
        ):
            with self.subTest(assets=assets):
                get = Mock(return_value=response(draft=False, prerelease=False, assets=assets))
                updater = ReleaseUpdates('1.0.0', get=get)
                self.assertEqual(updater.check('portable'), {
                    'status': 'available', 'version': '1.10.0', 'automatic': False,
                })
                with self.assertRaises(UpdateDownloadError):
                    updater.download('portable', '1.10.0', '.')
                get.assert_called_once()

    def test_stream_follows_github_redirect_and_commits_only_verified_bytes(self):
        package = asset()
        cdn = 'https://release-assets.githubusercontent.com/github-production-release-asset/1?ticket=x'
        get = Mock(side_effect=[
            response(draft=False, prerelease=False, assets=[package]),
            stream_response(302, headers={'Location': cdn}),
            stream_response(chunks=(b'test', b'', b' data'), headers={'Content-Length': '9'}),
        ])
        updater = ReleaseUpdates('1.0.0', get=get)
        progress = Mock()
        with TemporaryDirectory() as directory:
            destination = updater.download('portable', '1.10.0', directory, progress)
            self.assertEqual(destination.read_bytes(), b'test data')
            self.assertEqual(destination.name, package['name'])
            self.assertEqual(list(Path(directory).iterdir()), [destination])
        self.assertEqual(progress.call_args_list, [call(0, 9), call(4, 9), call(9, 9)])
        requests = get.call_args_list[1:]
        self.assertEqual([request.args[0] for request in requests], [package['browser_download_url'], cdn])
        self.assertTrue(all(request.kwargs['verify'] and not request.kwargs['allow_redirects']
                            for request in requests))

    def test_untrusted_redirect_is_not_fetched(self):
        for target in ('http://release-assets.githubusercontent.com/p', 'https://example.com/file.exe',
                       'https://release-assets.githubusercontent.com@example.com/p', '/somewhere-else'):
            with self.subTest(target=target), TemporaryDirectory() as directory:
                get = Mock(side_effect=[response(draft=False, prerelease=False, assets=[asset()]),
                                        stream_response(302, headers={'Location': target})])
                with self.assertRaises(UpdateDownloadError):
                    ReleaseUpdates('1.0.0', get=get).download('portable', '1.10.0', directory)
                self.assertEqual(get.call_count, 2)
                self.assertEqual(list(Path(directory).iterdir()), [])

    def test_corrupt_short_oversized_and_interrupted_streams_leave_no_file(self):
        for download in (
            stream_response(chunks=[b'bad bytes']), stream_response(chunks=[b'short']),
            stream_response(chunks=[b'test data', b'extra']),
            stream_response(headers={'Content-Length': '10'}), requests.Timeout(),
        ):
            with self.subTest(download=download), TemporaryDirectory() as directory:
                get = Mock(side_effect=[response(draft=False, prerelease=False, assets=[asset()]), download])
                with self.assertRaises(UpdateDownloadError):
                    ReleaseUpdates('1.0.0', get=get).download('portable', '1.10.0', directory)
                self.assertEqual(list(Path(directory).iterdir()), [])

    def test_download_requires_the_version_shown_to_the_user(self):
        get = Mock(return_value=response(draft=False, prerelease=False, assets=[asset()]))
        with self.assertRaises(UpdateDownloadError):
            ReleaseUpdates('1.0.0', get=get).download('portable', '1.9.9', '.')
        get.assert_called_once()
