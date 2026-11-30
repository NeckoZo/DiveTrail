"""Extract opt-in feedback JPEGs from an admin JSONL export into a new directory."""
import argparse
import base64
import json
from pathlib import Path
import re


def extract(source, destination):
    destination.mkdir(parents=True, exist_ok=False)
    count = 0
    with source.open(encoding='utf-8-sig') as stream:
        for line in stream:
            row = json.loads(line)
            if not row.get('pictures'):
                continue
            receipt = row.get('receipt')
            pictures = row['pictures']
            if not isinstance(receipt, str) or not re.fullmatch(r'[0-9a-f]{16}', receipt):
                raise ValueError('Invalid report receipt')
            if not isinstance(pictures, list) or not 1 <= len(pictures) <= 2:
                raise ValueError('Unexpected image count')
            for i, encoded in enumerate(pictures, 1):
                if not isinstance(encoded, str) or len(encoded) > 320000:
                    raise ValueError('Invalid attachment')
                image = base64.b64decode(encoded, validate=True)
                if not image.startswith(b'\xff\xd8\xff') or not image.endswith(b'\xff\xd9'):
                    raise ValueError('Expected a JPEG')
                with (destination / f'{receipt}-{i}.jpg').open('xb') as out:
                    out.write(image)
                count += 1
    return count


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    print(f'{extract(args.source, args.destination)} JPEG')
