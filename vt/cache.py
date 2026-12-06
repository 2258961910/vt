"""翻译结果缓存（sqlite），让长视频可以断点续跑。"""

from __future__ import annotations

import hashlib
import sqlite3
import threading
from pathlib import Path


class TranslationCache:
    def __init__(self, path: str | Path, enabled: bool = True):
        self.enabled = enabled
        self.path = Path(path)
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None
        if self.enabled:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS tr ("
                "k TEXT PRIMARY KEY, model TEXT, lang TEXT, src TEXT, dst TEXT)"
            )
            self._conn.commit()

    @staticmethod
    def key(text: str, cap: int, model: str, lang: str, variant: str = "") -> str:
        raw = f"{model}\x00{lang}\x00{variant}\x00{cap}\x00{text}".encode("utf-8")
        return hashlib.sha1(raw).hexdigest()

    def get(self, text: str, cap: int, model: str, lang: str,
            variant: str = "") -> str | None:
        if not self._conn:
            return None
        k = self.key(text, cap, model, lang, variant)
        with self._lock:
            row = self._conn.execute("SELECT dst FROM tr WHERE k = ?", (k,)).fetchone()
        return row[0] if row else None

    def put(self, text: str, cap: int, model: str, lang: str, dst: str,
            variant: str = "") -> None:
        if not self._conn or not dst:
            return
        k = self.key(text, cap, model, lang, variant)
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO tr (k, model, lang, src, dst) VALUES (?,?,?,?,?)",
                (k, model, lang, text, dst),
            )
            self._conn.commit()

    def close(self) -> None:
        if self._conn:
            self._conn.close()
            self._conn = None
