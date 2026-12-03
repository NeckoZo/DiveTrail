"""Build direct in-app update deltas from archived release packages."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys
from zipfile import ZIP_DEFLATED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from matchlog.portable_update import DELTA_MANIFEST, _archive_items
from matchlog.release_updates import delta_name, version_parts


def inventory(archive, edition):
    prefix, _ = archive.namelist()[0].split('/', 1)
    items = {
        '/'.join(parts): entry for entry, parts in _archive_items(archive, prefix, installed=edition == 'installed')
    }
    version = json.loads(archive.read(items['ui/changelog.json']))['version']
    if version_parts(version) is None or prefix != f'DiveTrail-{version}-{edition}-win-x64':
        raise ValueError('Packaged application edition or version does not match its file layout.')
    digests = {}
    for name, entry in items.items():
        with archive.open(entry) as stream:
            digests[name] = [entry.file_size, hashlib.file_digest(stream, 'sha256').hexdigest()]
    return version, items, digests


def build(target, bases, edition, output):
    output.mkdir(parents=True, exist_ok=True)
    results = []
    with ZipFile(target) as release:
        version, entries, wanted = inventory(release, edition)
        seen = set()
        for base in bases:
            with ZipFile(base) as archive:
                current, _, existing = inventory(archive, edition)
            if version_parts(current) >= version_parts(version) or current in seen:
                raise ValueError(f'Expected a unique older release, got {current}.')
            seen.add(current)
            reuse = {name: info for name, info in wanted.items() if existing.get(name) == info}
            destination = output / delta_name(version, current, edition)
            temporary = destination.with_suffix('.zip.part')
            try:
                with ZipFile(temporary, 'w', ZIP_DEFLATED, compresslevel=9) as delta:
                    delta.writestr(DELTA_MANIFEST, json.dumps({
                        'format': 1, 'edition': edition, 'from': current, 'to': version, 'reuse': reuse,
                    }, separators=(',', ':')))
                    for name, entry in entries.items():
                        if name not in reuse:
                            with release.open(entry) as source, delta.open(entry.filename, 'w') as output_file:
                                shutil.copyfileobj(source, output_file)
                if temporary.stat().st_size >= target.stat().st_size:
                    raise ValueError(f'{current}: delta does not save bytes compared with the full package.')
                temporary.replace(destination)
            finally:
                temporary.unlink(missing_ok=True)
            results.append(destination)
    return results


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--edition', choices=('portable', 'installed'), required=True)
    parser.add_argument('--target', type=Path, required=True)
    parser.add_argument('--base', type=Path, action='append', required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    for delta in build(args.target, args.base, args.edition, args.output):
        print(f'{delta.name} {delta.stat().st_size:,} bytes')
