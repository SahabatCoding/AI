"""Memory personal dan global. Isinya pertanyaan berplaceholder dan query spec, tanpa nilai data.

Memory tidak pernah dikirim ke LLM. Spec dari memory tetap melewati filter (draf, hak akses) dan validator.
"""
import json
import re
import sqlite3
import time
from contextlib import closing

from common import ROOT

DAY = 86400
TABLES = """
CREATE TABLE IF NOT EXISTS memory_personal (user_id TEXT, kunci TEXT, spec TEXT, metrik TEXT, versi INTEGER,
  sumber TEXT, dipakai INTEGER DEFAULT 0, terakhir REAL, status TEXT DEFAULT 'aktif', PRIMARY KEY (user_id, kunci));
CREATE TABLE IF NOT EXISTS memory_pilihan (user_id TEXT, kunci TEXT, jenis TEXT, pilihan TEXT, label TEXT,
  berturut INTEGER, terakhir REAL, PRIMARY KEY (user_id, kunci));
CREATE TABLE IF NOT EXISTS memory_term (user_id TEXT, istilah TEXT, metrik TEXT, dipakai INTEGER DEFAULT 0,
  PRIMARY KEY (user_id, istilah));
CREATE TABLE IF NOT EXISTS memory_global (id INTEGER PRIMARY KEY, kunci TEXT UNIQUE, spec TEXT, metrik TEXT,
  versi INTEGER, status TEXT, asal TEXT, diusulkan REAL, diputuskan REAL, oleh TEXT);
CREATE TABLE IF NOT EXISTS memory_sinonim (istilah TEXT, metrik TEXT, user_id TEXT, dipilih INTEGER, terakhir REAL,
  PRIMARY KEY (istilah, metrik, user_id));
CREATE TABLE IF NOT EXISTS memory_akses (waktu REAL, user_id TEXT, kunci TEXT);
"""


def normalize(question):
    return " ".join(re.sub(r"[^a-z0-9_{} ]+", " ", question.lower()).split())


class Memory:
    def __init__(self, config, registry):
        self.path = ROOT / config["path"]
        self.config = config
        self.metrics = {m["id"]: m for m in registry["metrik"]}
        with closing(sqlite3.connect(self.path)) as con:
            con.executescript(TABLES)

    def _run(self, sql, params=()):
        with closing(sqlite3.connect(self.path, timeout=10)) as con, con:
            con.row_factory = sqlite3.Row
            cursor = con.execute(sql, params)
            return [dict(row) for row in cursor.fetchall()] if cursor.description else cursor.rowcount

    # --- dipakai runner ---------------------------------------------------------------------

    def find(self, user, question, group):
        """(spec JSON, sumber) dari memory personal lalu global; None bila tidak ada yang sah."""
        key = normalize(question)
        rows = self._run("SELECT * FROM memory_personal WHERE user_id=? AND kunci=? AND status='aktif'", (user, key))
        if rows:
            old = time.time() - rows[0]["terakhir"] > self.config["kedaluwarsa_hari"] * DAY
            if not old and self._valid(rows[0], group):
                return rows[0]["spec"], "memory personal"
            self.deactivate(user, question)
        if self._run("SELECT 1 FROM memory_personal WHERE user_id=? AND kunci=? AND status='salah'", (user, key)):
            return None  # user pernah menandai salah, jangan dijawab dari pola global yang mungkin sama
        rows = self._run("SELECT * FROM memory_global WHERE kunci=? AND status='disetujui'", (key,))
        return (rows[0]["spec"], "memory global") if rows and self._valid(rows[0], group) else None

    def _valid(self, row, group):
        metric = self.metrics.get(row["metrik"])
        return bool(metric and metric["status"] == "tervalidasi" and metric["versi"] == row["versi"]
                    and group in metric["grup_akses"])

    def save(self, user, question, spec, source):
        """Dipanggil setelah jawaban berhasil. Spec yang pernah ditandai salah tidak aktif lagi sendiri."""
        key, now = normalize(question), time.time()
        self._run("INSERT INTO memory_personal (user_id, kunci, spec, metrik, versi, sumber, dipakai, terakhir)"
                  " VALUES (?,?,?,?,?,?,1,?) ON CONFLICT(user_id, kunci) DO UPDATE SET dipakai=dipakai+1,"
                  " terakhir=excluded.terakhir,"
                  " status=CASE WHEN status='salah' AND spec=excluded.spec THEN 'salah' ELSE 'aktif' END,"
                  " spec=excluded.spec, metrik=excluded.metrik, versi=excluded.versi",
                  (user, key, json.dumps(spec, sort_keys=True), spec["metric"],
                   self.metrics[spec["metric"]]["versi"], source, now))
        self._run("INSERT INTO memory_akses VALUES (?,?,?)", (now, user, key))

    def deactivate(self, user, question, status="nonaktif"):
        self._run("UPDATE memory_personal SET status=? WHERE user_id=? AND kunci=?",
                  (status, user, normalize(question)))

    def usual_choice(self, user, question):
        """Pilihan yang selalu sama dari user ini, supaya tidak ditanya lagi."""
        rows = self._run("SELECT jenis, pilihan, label FROM memory_pilihan WHERE user_id=? AND kunci=?"
                         " AND berturut>=?", (user, normalize(question), self.config["ingat_pilihan_setelah"]))
        return rows[0] if rows else None

    def remember_choice(self, user, question, kind, option, label):
        # Label bisa memuat tanggal atau nama cabang, jadi yang disimpan hanya label metrik.
        safe = label if kind == "metrik" else option.replace("_", " ")
        self._run("INSERT INTO memory_pilihan VALUES (?,?,?,?,?,1,?) ON CONFLICT(user_id, kunci) DO UPDATE SET"
                  " berturut=CASE WHEN pilihan=excluded.pilihan AND jenis=excluded.jenis THEN berturut+1 ELSE 1 END,"
                  " jenis=excluded.jenis, pilihan=excluded.pilihan, label=excluded.label, terakhir=excluded.terakhir",
                  (user, normalize(question), kind, option, safe, time.time()))

    def forget_choice(self, user, question):
        self._run("DELETE FROM memory_pilihan WHERE user_id=? AND kunci=?", (user, normalize(question)))

    def terms(self, user):
        """{istilah pribadi: istilah resmi metrik}. Diganti di lokal, jadi tidak sampai ke LLM."""
        rows = self._run("SELECT istilah, metrik FROM memory_term WHERE user_id=?", (user,))
        return {r["istilah"]: self.metrics[r["metrik"]]["sinonim"][0].lower() for r in rows
                if r["metrik"] in self.metrics}

    def count_terms(self, user, terms):
        for term in terms:
            self._run("UPDATE memory_term SET dipakai=dipakai+1 WHERE user_id=? AND istilah=?", (user, term))

    def count_synonym(self, user, term, metric_id):
        """User mengklik saran: catat sebagai calon sinonim. Kamus hanya diubah oleh pemilik bisnis."""
        self._run("INSERT INTO memory_sinonim VALUES (?,?,?,1,?) ON CONFLICT DO UPDATE SET dipilih=dipilih+1,"
                  " terakhir=excluded.terakhir", (term, metric_id, user, time.time()))

    def synonyms(self):
        return self._run("SELECT istilah, metrik, SUM(dipilih) dipilih, COUNT(*) pengguna FROM memory_sinonim"
                         " GROUP BY istilah, metrik ORDER BY dipilih DESC")

    def bonus(self, user):
        """Tambahan skor filter untuk metrik yang sering dipakai user (bobot 0 = mati)."""
        weight = self.config["bonus_skor"]
        rows = self._run("SELECT metrik, SUM(dipakai) n FROM memory_personal WHERE user_id=? AND status='aktif'"
                         " GROUP BY metrik", (user,)) if weight else []
        total = sum(r["n"] for r in rows)
        return {r["metrik"]: round(weight * r["n"] / total, 2) for r in rows} if total else {}

    # --- dipakai halaman --------------------------------------------------------------------

    def listing(self, user):
        return {"entri": self._run("SELECT kunci, metrik, sumber, dipakai, status, terakhir FROM memory_personal"
                                   " WHERE user_id=? ORDER BY terakhir DESC", (user,)),
                "pilihan": self._run("SELECT kunci, label, berturut FROM memory_pilihan WHERE user_id=?"
                                     " ORDER BY terakhir DESC", (user,)),
                "istilah": self._run("SELECT istilah, metrik, dipakai FROM memory_term WHERE user_id=?", (user,)),
                "ingat_setelah": self.config["ingat_pilihan_setelah"]}

    def delete(self, user, kind, key=None):
        places = {"entri": ("memory_personal", "kunci"), "pilihan": ("memory_pilihan", "kunci"),
                  "istilah": ("memory_term", "istilah")}
        if kind not in places:
            raise ValueError("Jenis memory tidak dikenal.")
        table, column = places[kind]
        if key is None:
            return self._run(f"DELETE FROM {table} WHERE user_id=?", (user,))
        return self._run(f"DELETE FROM {table} WHERE user_id=? AND {column}=?", (user, key))

    def add_term(self, user, term, metric_id, known_words):
        term = " ".join(str(term).lower().split())
        if not re.fullmatch(r"[a-z]{2,20}( [a-z]{2,20}){0,2}", term):
            raise ValueError("Istilah harus 1 sampai 3 kata, huruf saja.")
        if metric_id not in self.metrics or self.metrics[metric_id]["status"] != "tervalidasi":
            raise ValueError("Metrik tidak dikenal atau belum tervalidasi.")
        if any(word in known_words for word in term.split()):
            raise ValueError("Istilah memuat kata yang sudah punya arti di kamus. Pilih kata lain.")
        self._run("INSERT OR REPLACE INTO memory_term VALUES (?,?,?,0)", (user, term, metric_id))

    def proposals(self):
        """Segarkan usulan otomatis, lalu kembalikan semua entri global beserta angkanya."""
        limits, now = self.config["global"], time.time()
        total = self._run("SELECT COUNT(*) n FROM memory_akses")[0]["n"]
        stats = {r["kunci"]: r for r in self._run(
            "SELECT kunci, COUNT(*) n, COUNT(DISTINCT user_id) pengguna, MIN(waktu) awal"
            " FROM memory_akses GROUP BY kunci")}
        for key, row in stats.items():
            if (100 * row["n"] / total >= limits["ambang_persen"] and row["pengguna"] >= limits["min_pengguna"]
                    and now - row["awal"] >= limits["lama_hari"] * DAY):
                self._propose(key, "otomatis")
        rows = self._run("SELECT * FROM memory_global ORDER BY status='usulan' DESC, diusulkan DESC")
        for row in rows:
            used = stats.get(row["kunci"], {"n": 0, "pengguna": 0})
            row |= {"pengguna": used["pengguna"], "persen": round(100 * used["n"] / total, 1) if total else 0}
        return rows

    def _propose(self, key, origin, user=None):
        rows = self._run("SELECT * FROM memory_personal WHERE kunci=? AND status='aktif'"
                         " AND (? IS NULL OR user_id=?) ORDER BY terakhir DESC LIMIT 1", (key, user, user))
        if not rows:
            return 0
        row = rows[0]
        return self._run("INSERT OR IGNORE INTO memory_global (kunci, spec, metrik, versi, status, asal, diusulkan)"
                         " VALUES (?,?,?,?,'usulan',?,?)",
                         (key, row["spec"], row["metrik"], row["versi"], origin, time.time()))

    def propose(self, user, key):
        if not self._propose(key, "manual", user):
            raise ValueError("Pola ini sudah pernah diusulkan atau sedang tidak aktif.")

    def decide(self, entry_id, approve, by):
        if not self._run("UPDATE memory_global SET status=?, diputuskan=?, oleh=? WHERE id=?",
                         ("disetujui" if approve else "ditolak", time.time(), by, entry_id)):
            raise ValueError("Usulan tidak ditemukan.")
