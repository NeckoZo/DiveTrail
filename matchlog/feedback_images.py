"""Validate the two optional, explicitly selected feedback images."""
import base64
from io import BytesIO

from PIL import Image


def validated_images(pictures):
    if not isinstance(pictures, list) or len(pictures) > 2:
        raise ValueError('最多可附两张截图')
    clean = []
    for item in pictures:
        try:
            if not isinstance(item, str) or len(item) > 320000:
                raise ValueError()
            with Image.open(BytesIO(base64.b64decode(item, validate=True))) as image:
                if image.format != 'JPEG' or max(image.size) > 1920:
                    raise ValueError()
                # Strip file metadata even if a different renderer supplies the picture.
                buf = BytesIO()
                pixels = image.convert('RGB')
                pixels.info.clear()
                for quality in (84, 70, 56, 42):
                    buf.seek(0)
                    buf.truncate()
                    pixels.save(buf, format='JPEG', quality=quality, optimize=True)
                    if buf.tell() <= 240000:
                        break
            data = base64.b64encode(buf.getvalue()).decode('ascii')
            if len(data) > 320000:
                raise ValueError()
            clean.append(data)
        except (ValueError, OSError, Image.DecompressionBombError) as error:
            raise ValueError('截图过大或格式无效，请裁剪后重试') from error
    return clean
