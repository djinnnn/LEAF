"""从本地缓存或 RFC Editor 获取正式 RFCXML。"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET


_RFC_ID_PATTERN = re.compile(r"RFC(\d+)", flags=re.IGNORECASE)


class RFCXMLFetcher:
    """按 RFC ID 获取 XML；只有缓存缺失时才访问网络。"""

    def __init__(
        self,
        cache_dir: Path,
        *,
        base_url: str = "https://www.rfc-editor.org/rfc",
        timeout: float = 30.0,
        max_bytes: int = 20 * 1024 * 1024,
    ) -> None:
        self.cache_dir = cache_dir
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_bytes = max_bytes

    def get_or_download(self, rfc_id: str) -> Path:
        number = _rfc_number(rfc_id)
        path = self.cache_dir / f"rfc{number}.xml"
        if path.is_file():
            _validate_rfcxml(path.read_bytes(), number)
            return path

        request = Request(
            f"{self.base_url}/rfc{number}.xml",
            headers={"User-Agent": "LEAF-RFC-Agent/0.1"},
        )
        with urlopen(request, timeout=self.timeout) as response:
            data = response.read(self.max_bytes + 1)
        if len(data) > self.max_bytes:
            raise ValueError(f"RFC{number} XML exceeds {self.max_bytes} bytes")
        _validate_rfcxml(data, number)

        self.cache_dir.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".xml.tmp")
        temporary.write_bytes(data)
        temporary.replace(path)
        return path


def _rfc_number(rfc_id: str) -> str:
    match = _RFC_ID_PATTERN.fullmatch(rfc_id)
    if match is None or int(match.group(1)) <= 0:
        raise ValueError(f"invalid RFC ID: {rfc_id!r}")
    return str(int(match.group(1)))


def _validate_rfcxml(data: bytes, expected_number: str) -> None:
    try:
        root = ET.fromstring(data)
    except ET.ParseError as error:
        raise ValueError(f"downloaded RFCXML is invalid: {error}") from error
    if root.tag.rsplit("}", 1)[-1] != "rfc":
        raise ValueError("downloaded XML root is not <rfc>")
    if root.attrib.get("number") != expected_number:
        raise ValueError(
            f"downloaded RFC number is {root.attrib.get('number')!r}, "
            f"expected {expected_number!r}"
        )
