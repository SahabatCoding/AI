"""Kamus bisnis lokal: nilai bisnis dari tabel/kolom yang DIDAFTARKAN di config.yaml.

- Hanya tabel/kolom di `kamus_bisnis.sumber` yang boleh dibaca. Ini dipaksa authorizer SQLite pada
  koneksi read-only, jadi salah ketik atau tambahan query tidak bisa membaca kolom lain.
- Satu snapshot per proses (cache di memori) + salinan di `kamus.db`, sehingga pertanyaan tidak
  membaca database setiap kali. Sidik data dicek ulang tiap `sinkron_menit`.
- Sinkron gagal: snapshot lama tetap dipakai untuk menyamarkan, tetapi kamus ditandai usang.
  Kamus usang TIDAK melonggarkan apa pun; justru fitur istilah baru dimatikan (lihat sanitizer).
- Isi kamus tidak pernah dikirim ke LLM.
"""
import hashlib
import sqlite3
import threading
import time
from contextlib import closing

from common import ROOT, StageStop, connect_readonly

TREATMENTS = ("placeholder", "blokir")
TABLES = """
CREATE TABLE IF NOT EXISTS kamus_nilai (db TEXT, sumber TEXT, nilai TEXT, perlakuan TEXT, dimensi TEXT,
  PRIMARY KEY (db, sumber, nilai));
CREATE TABLE IF NOT EXISTS kamus_meta (db TEXT PRIMARY KEY, sidik TEXT, diperbarui REAL, dicek REAL, status TEXT);
"""
_LOCK = threading.RLock()
_INSTANCES = {}
PATH_OVERRIDE = None  # tes mengarahkan kamus.db ke folder sementara


def _source_name(source):
    return f"{source['tabel']}.{source['kolom']}"


def _validate(sources):
    for source in sources:
        if source.get("perlakuan") not in TREATMENTS:
            raise ValueError(f"kamus_bisnis: perlakuan {_source_name(source)} harus salah satu {TREATMENTS}.")
        if source["perlakuan"] == "placeholder" and not source.get("dimensi"):
            raise ValueError(f"kamus_bisnis: sumber {_source_name(source)} butuh `dimensi`.")
        if not (source["tabel"].isidentifier() and source["kolom"].isidentifier()):
            raise ValueError("kamus_bisnis: nama tabel/kolom tidak sah.")


def restricted_connection(db_path, allowed):
    """Koneksi read-only yang hanya boleh SELECT dan membaca pasangan (tabel, kolom) di `allowed`."""
    def authorizer(action, arg1, arg2, _db, _trigger):
        if action == sqlite3.SQLITE_SELECT:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_READ and (arg1, arg2) in allowed:
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    con = connect_readonly(db_path)
    con.set_authorizer(authorizer)
    return con


def read_sources(db_path, sources, limit):
    """{sumber: [nilai]} lewat koneksi read-only yang hanya boleh membaca kolom terdaftar."""
    con = restricted_connection(db_path, {(s["tabel"], s["kolom"]) for s in sources})
    try:
        values = {}
        for source in sources:
            rows = con.execute(f"SELECT DISTINCT {source['kolom']} FROM {source['tabel']}"
                               f" WHERE {source['kolom']} IS NOT NULL LIMIT ?", (limit + 1,)).fetchall()
            if len(rows) > limit:
                raise ValueError(f"kamus_bisnis: {_source_name(source)} melebihi {limit} nilai.")
            values[_source_name(source)] = sorted(str(r[0]) for r in rows)
        return values
    finally:
        con.close()


def fingerprint(values):
    return hashlib.sha256(repr(sorted(values.items())).encode()).hexdigest()[:16]


class BusinessDictionary:
    """Gunakan `BusinessDictionary.get(config)` supaya satu proses memakai satu snapshot."""

    def __init__(self, config, reader=read_sources, clock=time.time):
        settings = config["kamus_bisnis"]
        self.sources = settings["sumber"]
        _validate(self.sources)
        self.db = str((ROOT / config["database"]["path"]).resolve())
        self.path = PATH_OVERRIDE or ROOT / settings["path"]
        self.interval = settings["sinkron_menit"] * 60
        self.max_age = settings["maks_usang_jam"] * 3600
        self.limit = settings["maks_nilai_per_sumber"]
        self.reader, self.clock = reader, clock
        self.values, self.version, self.updated, self.checked, self.status = {}, "", 0.0, 0.0, "kosong"
        with closing(sqlite3.connect(self.path)) as con, con:
            con.executescript(TABLES)
        self._load_local()
        self.sync(force=not self.values)

    @classmethod
    def get(cls, config):
        key = (str((ROOT / config["database"]["path"]).resolve()), str(PATH_OVERRIDE or config["kamus_bisnis"]["path"]),
               repr(config["kamus_bisnis"]))
        with _LOCK:
            item = _INSTANCES.get(key)
            if item is None:
                item = _INSTANCES[key] = cls(config)
        item.sync()
        return item

    @staticmethod
    def forget_all():
        """Untuk tes: buang semua snapshot di memori."""
        with _LOCK:
            _INSTANCES.clear()

    # --- sinkronisasi -----------------------------------------------------------------------

    def _load_local(self):
        with closing(sqlite3.connect(self.path)) as con:
            meta = con.execute("SELECT sidik, diperbarui, dicek, status FROM kamus_meta WHERE db=?",
                               (self.db,)).fetchone()
            rows = con.execute("SELECT sumber, nilai FROM kamus_nilai WHERE db=?", (self.db,)).fetchall()
        names = {_source_name(s) for s in self.sources}
        values = {name: [] for name in names}
        for source, value in rows:
            if source in names:
                values[source].append(value)
        if meta and rows and {k for k, v in values.items() if v} <= names:
            self.values = {k: sorted(v) for k, v in values.items()}
            self.version, self.updated, self.checked, self.status = meta[0], meta[1], meta[2], "lokal"

    def sync(self, force=False):
        """Baca ulang sumber bila sudah waktunya. Gagal = snapshot lama tetap, status 'gagal'."""
        now = self.clock()
        if not force and now - self.checked < self.interval:
            return False
        with _LOCK:
            self.checked = now
            try:
                values = self.reader(self.db, self.sources, self.limit)
            except Exception as error:  # DB tidak bisa dibaca: jangan pernah melonggarkan
                self.status = "gagal"
                self.error = type(error).__name__
                if not self.values:
                    raise StageStop("Kamus bisnis belum tersedia. Pertanyaan ditahan demi keamanan.",
                                    "kamus_tidak_tersedia") from error
                return False
            version = fingerprint(values)
            if version != self.version:
                self._save(values, version, now)
            self.values, self.version, self.updated, self.status = values, version, now, "sinkron"
            with closing(sqlite3.connect(self.path)) as con, con:
                con.execute("UPDATE kamus_meta SET dicek=?, diperbarui=?, status=? WHERE db=?",
                            (now, now, self.status, self.db))
            return True

    def refresh(self, user_id, access):
        """Refresh manual, hanya admin."""
        if not access.is_admin(user_id):
            raise PermissionError("Hanya admin yang boleh menyegarkan kamus bisnis.")
        self.sync(force=True)
        return self.info()

    def _save(self, values, version, now):
        by_name = {_source_name(s): s for s in self.sources}
        with closing(sqlite3.connect(self.path)) as con, con:
            con.execute("DELETE FROM kamus_nilai WHERE db=?", (self.db,))
            con.executemany("INSERT INTO kamus_nilai VALUES (?,?,?,?,?)",
                            [(self.db, name, value, by_name[name]["perlakuan"], by_name[name].get("dimensi"))
                             for name, items in values.items() for value in items])
            con.execute("INSERT OR REPLACE INTO kamus_meta VALUES (?,?,?,?,?)",
                        (self.db, version, now, now, "sinkron"))

    # --- dipakai sanitizer dan payload ------------------------------------------------------

    def stale(self):
        return self.status == "gagal" or self.clock() - self.updated > self.max_age

    def dimension_values(self):
        """{dimensi: [nilai asli]} untuk sumber berperlakuan placeholder."""
        result = {}
        for source in self.sources:
            if source["perlakuan"] == "placeholder":
                result.setdefault(source["dimensi"], []).extend(self.values.get(_source_name(source), []))
        return {k: sorted(set(v)) for k, v in result.items()}

    def blocked(self):
        """{nilai huruf kecil: nama sumber} untuk sumber berperlakuan blokir."""
        return {value.lower(): _source_name(source) for source in self.sources if source["perlakuan"] == "blokir"
                for value in self.values.get(_source_name(source), [])}

    def all_values(self):
        return {value for items in self.values.values() for value in items}

    def info(self):
        """Ringkasan tanpa isi kamus, aman untuk log."""
        return {"versi": self.version, "status": "usang" if self.stale() else self.status,
                "jumlah": {name: len(items) for name, items in self.values.items()}}
