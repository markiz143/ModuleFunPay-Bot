from __future__ import annotations

import io
import logging
import time
from urllib.parse import urlparse

import requests
from PIL import Image, UnidentifiedImageError

logger = logging.getLogger(__name__)

MAX_IMAGE_BYTES = 8 * 1024 * 1024
DOWNLOAD_TIMEOUT_SEC = 15
MAX_UPLOAD_FAILURES = 3

IMAGE_FIELD = "fields[images]"


def kosell_image_url(product: dict | None) -> str:
    if not isinstance(product, dict):
        return ""
    for key in ("header_image", "image", "product_image", "image_url"):
        value = str(product.get(key) or "").strip()
        if value:
            return value
    return ""


def _valid_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def download_png(url: str, *, proxies: dict | None = None, timeout: int = DOWNLOAD_TIMEOUT_SEC) -> io.BytesIO:
    if not _valid_url(url):
        raise ValueError("ссылка на картинку некорректна")
    with requests.get(
        url, timeout=timeout, stream=True, proxies=proxies,
        headers={"User-Agent": "Mozilla/5.0"},
    ) as response:
        response.raise_for_status()
        declared = int(response.headers.get("Content-Length") or 0)
        if declared > MAX_IMAGE_BYTES:
            raise ValueError("картинка слишком большая")
        chunks: list[bytes] = []
        size = 0
        for chunk in response.iter_content(64 * 1024):
            size += len(chunk)
            if size > MAX_IMAGE_BYTES:
                raise ValueError("картинка слишком большая")
            chunks.append(chunk)
    raw = io.BytesIO(b"".join(chunks))
    try:
        with Image.open(raw, formats=("PNG", "JPEG", "WEBP", "GIF")) as source:
            source.seek(0)
            rendered = io.BytesIO()
            source.convert("RGBA").save(rendered, format="PNG")
    except (UnidentifiedImageError, OSError) as error:
        raise ValueError("файл не является картинкой") from error
    rendered.seek(0)
    rendered.name = "game.png"
    return rendered


class LotImageUploader:
    def __init__(self, fp, *, account_id: int):
        self._fp = fp
        self._account_id = account_id
        self._ids: dict[str, int | None] = {}
        self._upload_failures = 0
        self.last_error = ""

    def image_id(self, url: str) -> int | None:
        url = str(url or "").strip()
        if not url:
            self.last_error = "у игры в KOSell нет картинки"
            return None
        if url in self._ids:
            return self._ids[url]
        if self._upload_failures >= MAX_UPLOAD_FAILURES:
            self.last_error = "FunPay несколько раз не принял картинку — дальше лоты без картинок"
            return None
        proxy = getattr(self._fp, "proxy", None)
        proxies = proxy if isinstance(proxy, dict) and proxy else None
        try:
            picture = download_png(url, proxies=proxies)
        except (requests.RequestException, ValueError) as error:
            self.last_error = f"картинка не скачалась: {error}"
            logger.warning("[%s] lot image download failed: %s", self._account_id, error)
            self._ids[url] = None
            return None
        image_id: int | None = None
        for attempt in range(2):
            try:
                picture.seek(0)
                image_id = int(self._fp.upload_image(picture, type_="offer"))
                break
            except Exception as error:
                self.last_error = f"FunPay не принял картинку: {error}"
                logger.warning("[%s] lot image upload failed (try %s): %s", self._account_id, attempt + 1, error)
                if attempt == 0:
                    time.sleep(2)
        if image_id is None or image_id <= 0:
            self._upload_failures += 1
            return None
        self._ids[url] = image_id
        self.last_error = ""
        return image_id


def attach_image(fields: dict, image_id: int | None) -> bool:
    if not image_id:
        return False
    fields[IMAGE_FIELD] = str(int(image_id))
    return True
