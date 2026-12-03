"""Find stable releases and stage verified Windows update packages."""

from contextlib import suppress
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import Lock
import time
from urllib.parse import urljoin, urlsplit

import requests


REPOSITORY = 'NeckoZo/DiveTrail'
WEBSITE = 'https://neckozo.github.io/DiveTrail/'
RELEASES = f'https://github.com/{REPOSITORY}/releases'
RELEASE_API = f'https://api.github.com/repos/{REPOSITORY}/releases/latest'
VERSION = re.compile(r'v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})', re.ASCII)
DIGEST = re.compile(r'sha256:([0-9a-f]{64})', re.ASCII)
ASSET_SUFFIX = {'installed': 'setup-win-x64.exe', 'portable': 'portable-win-x64.zip'}
ASSET_HOSTS = frozenset({'release-assets.githubusercontent.com', 'objects.githubusercontent.com',
                         'github-releases.githubusercontent.com'})
REDIRECT_CODES = {301, 302, 303, 307, 308}
MAX_ASSET_SIZE = 512 * 1024 * 1024
DOWNLOAD_SECONDS = 30 * 60
NOTES_LIMIT = 1800


class UpdateDownloadError(RuntimeError):
    """A download failure that can be shown in the update dialog."""


@dataclass(frozen=True)
class ReleaseAsset:
    name: str
    url: str
    size: int
    sha256: str


def version_parts(value):
    match = VERSION.fullmatch(value) if isinstance(value, str) else None
    return tuple(map(int, match.groups())) if match else None


def delta_name(version, current, edition):
    return f'DiveTrail-{version}-from-{current}-{edition}-delta-win-x64.zip'


def release_assets(release, version, current=None):
    """Accept only the edition packages associated with the official release tag."""
    assets = release.get('assets')
    if (release.get('draft') is not False or release.get('prerelease') is not False
            or not isinstance(assets, list)):
        return {}
    selected = {}
    names = {edition: f'DiveTrail-{version}-{suffix}' for edition, suffix in ASSET_SUFFIX.items()}
    if current is not None:
        names.update({(edition, 'delta'): delta_name(version, current, edition) for edition in ASSET_SUFFIX})
    for key, name in names.items():
        matches = [item for item in assets if isinstance(item, dict) and item.get('name') == name]
        if len(matches) != 1:
            continue
        item = matches[0]
        url = f'{RELEASES}/download/{release["tag_name"]}/{name}'
        raw_digest = item.get('digest')
        digest = DIGEST.fullmatch(raw_digest) if isinstance(raw_digest, str) else None
        size = item.get('size')
        if (item.get('state') == 'uploaded' and item.get('browser_download_url') == url
                and digest and type(size) is int and 0 < size <= MAX_ASSET_SIZE):
            selected[key] = ReleaseAsset(name, url, size, digest[1])
    return selected


def asset_redirect(current, location):
    if not isinstance(location, str) or not location or any(ord(char) <= 32 for char in location):
        raise UpdateDownloadError('更新下载地址无效，请到发布页手动下载。')
    try:
        target = urljoin(current, location)
        parsed = urlsplit(target)
        if parsed.scheme == 'https' and parsed.netloc in ASSET_HOSTS and parsed.path and not parsed.fragment:
            return target
    except ValueError:
        pass
    raise UpdateDownloadError('更新下载地址不受信任，请到发布页手动下载。')


class ReleaseUpdates:
    def __init__(self, version, get=None, clock=None):
        self._installed = version_parts(version)
        self._get = get or requests.get
        self._clock = clock or time.monotonic
        self._lock = Lock()
        self._expires = float('-inf')
        self._result = {'status': 'unavailable'}
        self._assets = {}

    def _refresh(self):
        if self._clock() < self._expires:
            return
        self._assets = {}
        try:
            response = self._get(
                RELEASE_API, timeout=(2, 4), allow_redirects=False,
                headers={'Accept': 'application/vnd.github+json', 'User-Agent': 'DiveTrail'},
            )
            if response.status_code != 200:
                raise ValueError('Latest release unavailable')
            release = response.json()
            newest = version_parts(release.get('tag_name')) if isinstance(release, dict) else None
            if not newest or not self._installed or release.get('draft') or release.get('prerelease'):
                raise ValueError('Invalid stable release')
            version = '.'.join(map(str, newest))
            available = newest > self._installed
            self._result = {'status': 'available' if available else 'current', 'version': version}
            if available:
                current = '.'.join(map(str, self._installed))
                self._assets = release_assets(release, version, current)
                body = release.get('body')
                if isinstance(body, str) and (notes := body.strip()):
                    self._result['notes'] = notes[:NOTES_LIMIT - 1] + '…' if len(notes) > NOTES_LIMIT else notes
        except (requests.RequestException, ValueError):
            self._result = {'status': 'unavailable'}
        self._expires = self._clock() + (600 if self._result['status'] == 'unavailable' else 3600)

    def _delta(self, edition):
        delta = self._assets.get((edition, 'delta'))
        full = self._assets.get(edition)
        return delta if delta and (not full or delta.size < full.size) else None

    def check(self, edition=None, *, force=False):
        with self._lock:
            if force:self._expires=float('-inf')
            self._refresh()
            result = self._result.copy()
            if edition is not None and result['status'] == 'available':
                full = self._assets.get(edition) if isinstance(edition, str) else None
                delta = self._delta(edition) if isinstance(edition, str) else None
                asset = delta or full
                result['automatic'] = asset is not None
                if asset:
                    result['size'] = asset.size
                if delta:
                    result['incremental'] = True
                    if full:
                        result['full_size'] = full.size
            return result

    def download(self, edition, version, directory, progress=None, *, incremental=None):
        """Download into a private, existing staging directory and return the verified file."""
        with self._lock:
            self._refresh()
            if self._result['status'] != 'available' or self._result.get('version') != version:
                raise UpdateDownloadError('检测到的新版本已变化，请重新检查更新。')
            asset = None
            if isinstance(edition, str):
                if incremental is not False:
                    asset = self._delta(edition)
                if asset is None and incremental is not True:
                    asset = self._assets.get(edition)
        if not asset:
            raise UpdateDownloadError('这个版本未提供可校验的更新包，请到发布页手动下载。')

        partial = None
        try:
            destination = Path(directory).resolve(strict=True) / asset.name
            with NamedTemporaryFile(mode='wb', suffix='.part', prefix='.divetrail-',
                                    dir=destination.parent, delete=False) as stream:
                partial = Path(stream.name)
                self._download_asset(asset, stream, progress)
                stream.flush()
                os.fsync(stream.fileno())
            partial.replace(destination)
            return destination
        except requests.RequestException as error:
            raise UpdateDownloadError('下载更新失败，请检查网络后重试。') from error
        except OSError as error:
            raise UpdateDownloadError('无法保存更新包，请检查磁盘空间和文件夹权限。') from error
        finally:
            if partial is not None:
                with suppress(OSError):
                    partial.unlink(missing_ok=True)

    def _download_asset(self, asset, stream, progress):
        url = asset.url
        deadline = self._clock() + DOWNLOAD_SECONDS
        for _ in range(4):
            with self._get(url, stream=True, timeout=(8, 20), allow_redirects=False, verify=True,
                           headers={'Accept-Encoding': 'identity', 'User-Agent': 'DiveTrail'}) as response:
                if response.status_code in REDIRECT_CODES:
                    url = asset_redirect(url, response.headers.get('Location'))
                    continue
                if response.status_code != 200:
                    raise UpdateDownloadError('更新包暂时不可下载，请稍后重试。')
                length = response.headers.get('Content-Length')
                if length is not None and length != str(asset.size):
                    raise UpdateDownloadError('更新包大小与发布记录不符。')
                encoding = response.headers.get('Content-Encoding', 'identity')
                if encoding.lower() != 'identity':
                    raise UpdateDownloadError('更新包的传输格式与发布记录不符。')
                self._write_asset(asset, response, stream, deadline, progress)
                return
        raise UpdateDownloadError('更新下载地址跳转次数过多，请到发布页手动下载。')

    def _write_asset(self, asset, response, stream, deadline, progress):
        digest = hashlib.sha256()
        received = 0
        if progress is not None:
            progress(received, asset.size)
        for chunk in response.iter_content(chunk_size=1024 * 1024):
            if self._clock() > deadline:
                raise UpdateDownloadError('下载用时过长，请检查网络后重试。')
            if not chunk:
                continue
            received += len(chunk)
            if received > asset.size:
                raise UpdateDownloadError('更新包大小与发布记录不符。')
            stream.write(chunk)
            digest.update(chunk)
            if progress is not None:
                progress(received, asset.size)
        if received != asset.size or digest.hexdigest() != asset.sha256:
            raise UpdateDownloadError('更新包完整性校验失败，请重新下载。')
