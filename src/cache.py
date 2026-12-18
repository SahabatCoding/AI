"""Dua cache yang berbeda tujuan.

AnswerCache : jawaban lengkap, pertanyaan identik dari user yang sama, di memori, 5 menit.
PatternCache: balasan LLM per pola pertanyaan, di disk. Isinya hanya placeholder, tanpa nilai asli.
"""
import hashlib
import sqlite3
import time
from contextlib import closing

from common import ROOT


class AnswerCache:
    def __init__(self, seconds):
        self.seconds = seconds
        self.items = {}

    def get(self, key):
        saved = self.items.get(key)
        return saved[1] if saved and time.monotonic() - saved[0] < self.seconds else None

    def drop(self, key):
        self.items.pop(key, None)

    def put(self, key, answer):
        self.items[key] = (time.monotonic(), answer)


class PatternCache:
    """Kunci = hash dari payload persis + pengaturan LLM.

    Payload memuat pola pertanyaan, aturan, skema, dan metrik yang boleh dilihat grup user.
    Jadi bila salah satunya berubah, balasan lama otomatis tidak terpakai.
    """

    def __init__(self, path, days):
        self.path = ROOT / path
        self.seconds = days * 86400
        with closing(sqlite3.connect(self.path)) as con, con:
            con.execute("CREATE TABLE IF NOT EXISTS pola (kunci TEXT PRIMARY KEY, dibuat REAL, balasan TEXT)")

    @staticmethod
    def key(payload_json, llm_config):
        parts = [payload_json] + [str(llm_config[k]) for k in ("penyedia", "model", "reasoning_effort", "temperature")]
        return hashlib.sha256("\n".join(parts).encode()).hexdigest()

    def get(self, key):
        with closing(sqlite3.connect(self.path)) as con:
            row = con.execute("SELECT balasan FROM pola WHERE kunci = ? AND dibuat > ?",
                              (key, time.time() - self.seconds)).fetchone()
        return row[0] if row else None

    def delete(self, key):
        with closing(sqlite3.connect(self.path)) as con, con:
            con.execute("DELETE FROM pola WHERE kunci = ?", (key,))

    def clear(self):
        with closing(sqlite3.connect(self.path)) as con, con:
            return con.execute("DELETE FROM pola").rowcount

    def put(self, key, raw):
        with closing(sqlite3.connect(self.path)) as con, con:
            con.execute("INSERT OR REPLACE INTO pola VALUES (?,?,?)", (key, time.time(), raw))
