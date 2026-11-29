"""Опциональная проверка метаданных через exiftool (research.md R8)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any


class ExifTool:
    def __init__(self, binary: str = "exiftool") -> None:
        self.binary = binary

    def available(self) -> bool:
        return shutil.which(self.binary) is not None

    def read(self, path: Path) -> dict[str, Any] | None:
        """``exiftool -j -G`` без служебных полей файла; ``None``, если exiftool не установлен."""
        if not self.available():
            return None
        proc = subprocess.run(
            [self.binary, "-j", "-G", str(path)], capture_output=True, text=True, check=False
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        data = json.loads(proc.stdout)
        if not data:
            return None
        record: dict[str, Any] = data[0]
        return {
            k: v
            for k, v in record.items()
            if not k.startswith(("File:", "System:", "ExifTool:")) and k != "SourceFile"
        }
