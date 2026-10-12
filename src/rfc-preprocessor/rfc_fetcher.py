"""从本地缓存或 RFC Editor 获取正式 RFCXML。"""

from __future__ import annotations

import re
from pathlib import Path
import shutil
import subprocess
import sys
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET


_RFC_ID_PATTERN = re.compile(r"RFC(\d+)", flags=re.IGNORECASE)
_EXTERNAL_ENTITY_DECLARATION_PATTERN = re.compile(
    rb"<!ENTITY\s+([A-Za-z_][A-Za-z0-9_.-]*)\s+SYSTEM\s+[^>]+>"
)


class RFCXMLFetcher:
    """按 RFC ID 获取 XML；无法结构化时返回已缓存的原始 TXT。"""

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
        xml_path = self.cache_dir / f"rfc{number}.xml"
        text_path = self.cache_dir / f"rfc{number}.txt"

        # 已缓存的 XML 无论来源是官方文件还是 id2xml，都先校验再复用。
        if xml_path.is_file():
            _validate_rfcxml(xml_path.read_bytes(), number)
            return xml_path

        # 已缓存 TXT 仍重新尝试转换，使后来安装或修复的 id2xml 能补全结构。
        if text_path.is_file():
            if not text_path.read_bytes().strip():
                raise ValueError(f"RFC{number} cached text is empty")
            return self._get_or_convert_text(number, xml_path)

        # 优先使用 RFC Editor 提供的官方 XML；只有明确返回 404 才回退到文本转换。
        try:
            xml_data = self._download(f"{self.base_url}/rfc{number}.xml")
        except HTTPError as error:
            if error.code != 404:
                raise
            return self._get_or_convert_text(number, xml_path)

        # 官方 XML 先完成内容校验，再通过临时文件原子写入 reference 缓存。
        _validate_rfcxml(xml_data, number)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        temporary = xml_path.with_suffix(".xml.tmp")
        temporary.write_bytes(xml_data)
        temporary.replace(xml_path)
        return xml_path

    def _get_or_convert_text(self, number: str, xml_path: Path) -> Path:
        """下载缺少官方 XML 的 RFC 文本，并使用 id2xml 生成 RFCXML v3。"""

        # 原始 TXT 与生成 XML 并排保存，记录可复现的转换输入。
        text_path = self.cache_dir / f"rfc{number}.txt"
        if not text_path.is_file():
            text_data = self._download(f"{self.base_url}/rfc{number}.txt")
            if not text_data.strip():
                raise ValueError(f"RFC{number} text is empty")

            # TXT 同样采用临时文件替换，避免中断后留下看似完整的缓存。
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            temporary_text = text_path.with_suffix(".txt.tmp")
            temporary_text.write_bytes(text_data)
            temporary_text.replace(text_path)

        # 优先使用当前 Python 环境旁的命令，确保与 requirements 安装环境一致。
        sibling_executable = Path(sys.executable).with_name("id2xml")
        executable = (
            str(sibling_executable)
            if sibling_executable.is_file()
            else shutil.which("id2xml")
        )
        if executable is None:
            return text_path

        # id2xml 直接写临时 XML；失败时保留原始 TXT，便于检查或重新转换。
        temporary_xml = xml_path.with_suffix(".xml.tmp")
        command = [
            executable,
            "--v3",
            "--quiet",
            "--out",
            str(temporary_xml),
            str(text_path),
        ]
        try:
            subprocess.run(
                command,
                check=True,
                capture_output=True,
                text=True,
            )
        except subprocess.CalledProcessError:
            # 转换失败不阻塞第一层图；删除可能的临时 XML，保留完整 TXT 作为 Document。
            temporary_xml.unlink(missing_ok=True)
            return text_path

        # 转换结果只有通过统一 RFCXML 校验才能进入结构化缓存；否则退回完整 TXT。
        xml_data = _normalize_id2xml_output(temporary_xml.read_bytes())
        try:
            _validate_rfcxml(xml_data, number)
        except ValueError:
            temporary_xml.unlink(missing_ok=True)
            return text_path
        temporary_xml.write_bytes(xml_data)
        temporary_xml.replace(xml_path)
        return xml_path

    def _download(self, url: str) -> bytes:
        """从 RFC Editor 下载单个文件，并执行统一大小限制。"""

        # 所有 XML/TXT 请求使用相同的身份、超时和最大响应体设置。
        request = Request(
            url,
            headers={"User-Agent": "LEAF-RFC-Agent/0.1"},
        )
        with urlopen(request, timeout=self.timeout) as response:
            data = response.read(self.max_bytes + 1)
        if len(data) > self.max_bytes:
            raise ValueError(f"download exceeds {self.max_bytes} bytes: {url}")
        return data


def _rfc_number(rfc_id: str) -> str:
    match = _RFC_ID_PATTERN.fullmatch(rfc_id)
    if match is None or int(match.group(1)) <= 0:
        raise ValueError(f"invalid RFC ID: {rfc_id!r}")
    return str(int(match.group(1)))


def _normalize_id2xml_output(data: bytes) -> bytes:
    """移除生成 XML 对外部 bibliography entity 的解析依赖。"""

    # 正文引用已由 xref 表示；空实体只省略 parser 不使用的文末引用展开内容。
    return _EXTERNAL_ENTITY_DECLARATION_PATTERN.sub(
        rb'<!ENTITY \1 "">',
        data,
    )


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
