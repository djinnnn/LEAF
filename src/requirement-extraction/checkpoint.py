"""Atomic checkpoints for files exclusively owned by the current run."""
import json
import os
from pathlib import Path
import tempfile

def _checkpoint(path: Path, payload: dict) -> None:
    """只替换本次运行已独占创建的文件；同目录临时文件保证原子落盘。"""
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=f".{path.name}.", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(payload, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        # 只清理本函数创建的临时文件，不操作其他运行的结果或检查点。
        if temporary is not None and temporary.exists():
            temporary.unlink()
