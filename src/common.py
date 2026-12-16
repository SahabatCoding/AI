"""Hal yang dipakai bersama: config, kamus, normalisasi kata, koneksi read-only."""
import re
import sqlite3
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


class StageStop(Exception):
    """Menghentikan alur dengan sengaja. `outcome` menjelaskan jenis penolakan."""

    def __init__(self, message, outcome="ditolak", alternatives=()):
        super().__init__(message)
        self.outcome = outcome
        self.alternatives = list(alternatives)


def load_yaml(relative_path):
    return yaml.safe_load((ROOT / relative_path).read_text(encoding="utf-8"))


def load_config():
    return load_yaml("config.yaml")


def load_registry():
    return load_yaml("data/metric_registry.yaml")


def words(text):
    """Pecah teks jadi kata huruf kecil: 'Rata-rata OS' -> ['rata', 'rata', 'os']."""
    return re.findall(r"[a-z]+", text.lower())


def connect_readonly(path):
    # Path absolut tetap absolut; path relatif dihitung dari folder prototipe.
    return sqlite3.connect((ROOT / path).resolve().as_uri() + "?mode=ro", uri=True)


def load_dimension_values(db_path, registry):
    """Nilai asli tiap dimensi (nama cabang, dst.). Hanya dipakai lokal oleh sanitizer."""
    con = connect_readonly(db_path)
    try:
        return {d["id"]: [r[0] for r in con.execute(f"SELECT DISTINCT {d['kolom']} FROM {d['tabel']}")]
                for d in registry["dimensi"]}
    finally:
        con.close()
