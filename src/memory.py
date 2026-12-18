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
CREATE TABLE IF NOT EXISTS memory_istilah (id INTEGER PRIMARY KEY, istilah TEXT, arti TEXT, jenis TEXT,
  lingkup TEXT, datamart TEXT, grup TEXT, status TEXT, pengusul TEXT, dibuat REAL, terakhir REAL,
  dipakai INTEGER DEFAULT 0, versi_kamus TEXT, diputuskan REAL, oleh TEXT,
  UNIQUE (istilah, lingkup, datamart, grup));
CREATE TABLE IF NOT EXISTS memory_istilah_suara (id_istilah INTEGER, user_id TEXT, suara TEXT, waktu REAL,
  PRIMARY KEY (id_istilah, user_id));
"""
# Status memory istilah. Hanya `terkonfirmasi` berlaku untuk semua user; `kandidat` hanya untuk pengusulnya.
TERM_STATUSES = ("kandidat", "terkonfirmasi", "nonaktif", "salah")
TERM_RE = re.compile(r"[a-z]{2,20}( [a-z]{2,20}){0,2}")
# Istilah umum berlaku di semua divisi; istilah bisnis untuk data mart itu, per grup ('' = semua grup data mart).
SCOPE = "(i.lingkup='umum' OR (i.datamart=? AND i.grup IN (?, '')))"


def normalize(question):
    return " ".join(re.sub(r"[^a-z0-9_{} ]+", " ", question.lower()).split())


class Memory:
    def __init__(self, config, registry):
        self.path = ROOT / config["path"]
        self.config = config
        self.metrics = {m["id"]: m for m in registry["metrik"]}
        with closing(sqlite3.connect(self.path)) as con, con:
            con.executescript(TABLES)
            # memory.db yang dibuat versi sebelumnya belum punya kolom ini.
            have = {r[1] for r in con.execute("PRAGMA table_info(memory_istilah)")}
            for column, kind in (("metrik", "TEXT"), ("versi", "INTEGER")):
                if column not in have:
                    con.execute(f"ALTER TABLE memory_istilah ADD COLUMN {column} {kind}")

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

    def synonyms(self, with_status=False):
        """Calon sinonim beserta jumlah klik. `with_status` menambah status persetujuannya (untuk penyetuju)."""
        rows = self._run("SELECT istilah, metrik, SUM(dipilih) dipilih, COUNT(*) pengguna FROM memory_sinonim"
                         " GROUP BY istilah, metrik ORDER BY dipilih DESC")
        if with_status:
            for row in rows:
                found = self._run("SELECT status FROM memory_istilah WHERE istilah=? AND metrik=?",
                                  (row["istilah"], row["metrik"]))
                row["status"] = found[0]["status"] if found else "calon"
        return rows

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

    # --- memory istilah (pemetaan bahasa) ------------------------------------------------------
    # Lingkup `umum` berlaku di semua divisi; lingkup `bisnis` hanya untuk data mart dan grup yang sama.
    # Tidak ada nilai data di sini: istilah dan arti sudah lolos pemeriksaan sensitif dan allowlist.

    def lexicon(self, user, group, datamart, days):
        """{istilah: arti} yang boleh dipakai user ini. HANYA yang sudah disetujui penyetuju (terkonfirmasi);
        kandidat tidak dipakai ulang siapa pun. Suara 'salah' user ini membuat entri itu tidak dipakai untuknya.
        Sinonim metrik hanya berlaku bila metriknya masih tervalidasi, versinya sama, dan grup berhak;
        artinya diambil dari kamus metrik saat ini, bukan dari teks yang tersimpan."""
        rows = self._run(
            "SELECT i.istilah, i.arti, i.lingkup, i.metrik, i.versi FROM memory_istilah i WHERE i.arti != ''"
            " AND i.status='terkonfirmasi' AND " + SCOPE + " AND i.terakhir > ?"
            " AND NOT EXISTS (SELECT 1 FROM memory_istilah_suara s WHERE s.id_istilah=i.id AND s.user_id=?"
            " AND s.suara='salah') ORDER BY i.lingkup='bisnis' DESC",
            (datamart, group, time.time() - days * DAY, user))
        result = {}
        for row in rows:  # istilah bisnis (lebih sempit) didahulukan
            meaning = row["arti"]
            if row["metrik"]:
                metric = self.metrics.get(row["metrik"])
                if not (metric and metric["status"] == "tervalidasi" and metric["versi"] == row["versi"]
                        and group in metric["grup_akses"]):
                    continue
                meaning = metric["sinonim"][0].lower()
            result.setdefault(row["istilah"], meaning)
        return result

    def statuses(self, terms, user, group, datamart):
        """{istilah: status} untuk istilah yang dipakai, supaya jawaban bisa menandai yang belum dikonfirmasi."""
        result = {}
        for term in terms:
            rows = self._run("SELECT status FROM memory_istilah i WHERE istilah=? AND " + SCOPE +
                             " AND status IN ('terkonfirmasi','kandidat')"
                             " ORDER BY status='terkonfirmasi' DESC", (term, datamart, group))
            result[term] = rows[0]["status"] if rows else "kandidat"
        return result

    def add_candidate(self, term, meaning, kind, scope, user, group, datamart, dictionary_version):
        """Simpan pemetaan hasil LLM yang sudah divalidasi sebagai KANDIDAT. Tidak pernah langsung global."""
        term, meaning = " ".join(term.split()), " ".join(meaning.split())
        if not TERM_RE.fullmatch(term) or not TERM_RE.fullmatch(meaning) or kind not in ("kata", "instruksi"):
            raise ValueError("Pemetaan istilah tidak sah.")
        mart, grp = (datamart, group) if scope == "bisnis" else ("", "")
        now = time.time()
        self._run("INSERT INTO memory_istilah (istilah, arti, jenis, lingkup, datamart, grup, status, pengusul,"
                  " dibuat, terakhir, versi_kamus) VALUES (?,?,?,?,?,?,'kandidat',?,?,?,?)"
                  " ON CONFLICT (istilah, lingkup, datamart, grup) DO UPDATE SET terakhir=excluded.terakhir"
                  " WHERE status IN ('kandidat','terkonfirmasi') AND arti=excluded.arti",
                  (term, meaning, kind, scope, mart, grp, user, now, now, dictionary_version))

    def count_lexicon(self, terms, group, datamart):
        now = time.time()
        for term in terms:
            self._run("UPDATE memory_istilah AS i SET dipakai=dipakai+1, terakhir=? WHERE istilah=?"
                      " AND status='terkonfirmasi' AND " + SCOPE, (now, term, datamart, group))

    def vote(self, user, terms, verdict, group, datamart):
        """Suara user atas istilah yang dipakai di jawabannya. 'salah' pada kandidat langsung menonaktifkan.
        Suara 'benar' hanya informasi pendukung untuk penyetuju, tidak pernah mempromosikan sendiri."""
        if verdict not in ("benar", "salah"):
            raise ValueError("Suara harus benar atau salah.")
        for term in terms:
            for row in self._run("SELECT id, status FROM memory_istilah i WHERE istilah=? AND " + SCOPE,
                                 (term, datamart, group)):
                self._run("INSERT OR REPLACE INTO memory_istilah_suara VALUES (?,?,?,?)",
                          (row["id"], user, verdict, time.time()))
                if verdict == "salah" and row["status"] == "kandidat":
                    self._run("UPDATE memory_istilah SET status='salah' WHERE id=?", (row["id"],))

    def lexicon_listing(self):
        return self._run(
            "SELECT i.id, i.istilah, i.arti, i.jenis, i.lingkup, i.datamart, i.grup, i.status, i.pengusul,"
            " i.dipakai, i.oleh, i.metrik, (SELECT COUNT(*) FROM memory_istilah_suara s WHERE s.id_istilah=i.id"
            " AND s.suara='benar') benar, (SELECT COUNT(*) FROM memory_istilah_suara s WHERE s.id_istilah=i.id"
            " AND s.suara='salah') salah FROM memory_istilah i ORDER BY i.status='kandidat' DESC, i.terakhir DESC")

    def decide_term(self, entry_id, action, by):
        """Penyetuju: setujui (terkonfirmasi), nonaktifkan, tandai salah, atau aktifkan kembali sebagai kandidat."""
        status = {"setujui": "terkonfirmasi", "nonaktifkan": "nonaktif", "salah": "salah",
                  "kandidat": "kandidat"}.get(action)
        if status is None:
            raise ValueError("Aksi istilah tidak dikenal.")
        rows = self._run("SELECT metrik FROM memory_istilah WHERE id=?", (entry_id,))
        if not rows:
            raise ValueError("Istilah tidak ditemukan.")
        if status == "terkonfirmasi" and rows[0]["metrik"]:
            self._check_metric(rows[0]["metrik"])
            self._run("UPDATE memory_istilah SET versi=? WHERE id=?",
                      (self.metrics[rows[0]["metrik"]]["versi"], entry_id))
        self._run("UPDATE memory_istilah SET status=?, diputuskan=?, oleh=? WHERE id=?",
                  (status, time.time(), by, entry_id))

    def _check_metric(self, metric_id):
        metric = self.metrics.get(metric_id)
        if not metric or metric["status"] != "tervalidasi":
            raise ValueError("Metrik tidak dikenal atau belum tervalidasi.")
        return metric

    # --- sinonim metrik: bukti dari klik user, berlaku HANYA setelah disetujui penyetuju ------------

    def approve_synonym(self, term, metric_id, by, datamart, eligible):
        """Penyetuju menjadikan calon sinonim berlaku untuk data mart ini. Arti selalu sinonim resmi metrik,
        jadi definisi dan rumus tetap dari kamus metrik. Satu istilah hanya boleh menunjuk satu metrik."""
        metric = self._check_metric(metric_id)
        term = " ".join(str(term).lower().split())
        if not eligible(term):
            raise ValueError("Istilah tidak boleh dijadikan sinonim (sudah resmi, belum didukung, atau mirip data bisnis).")
        rows = self._run("SELECT id, metrik FROM memory_istilah WHERE istilah=? AND lingkup='bisnis' AND datamart=?"
                         " AND grup=''", (term, datamart))
        if rows and rows[0]["metrik"] != metric_id:
            raise ValueError("Istilah ini sudah menunjuk metrik lain. Nonaktifkan atau hapus dulu.")
        now = time.time()
        if rows:
            self._run("UPDATE memory_istilah SET status='terkonfirmasi', versi=?, arti=?, diputuskan=?, oleh=?,"
                      " terakhir=? WHERE id=?",
                      (metric["versi"], metric["sinonim"][0].lower(), now, by, now, rows[0]["id"]))
        else:
            self._run("INSERT INTO memory_istilah (istilah, arti, jenis, lingkup, datamart, grup, status, pengusul,"
                      " dibuat, terakhir, diputuskan, oleh, metrik, versi) VALUES"
                      " (?,?,'sinonim','bisnis',?,'','terkonfirmasi','',?,?,?,?,?,?)",
                      (term, metric["sinonim"][0].lower(), datamart, now, now, now, by, metric_id, metric["versi"]))

    def reject_synonym(self, term, metric_id):
        """Tolak calon: bukti klik dihapus. Sinonim yang sudah disetujui tidak ikut berubah."""
        return self._run("DELETE FROM memory_sinonim WHERE istilah=? AND metrik=?", (term, metric_id))

    def forget_synonym(self, user, term, metric_id):
        """User menandai jawaban salah: klik-nya tidak lagi dihitung sebagai bukti."""
        self._run("DELETE FROM memory_sinonim WHERE istilah=? AND metrik=? AND user_id=?", (term, metric_id, user))

    def correct_term(self, entry_id, meaning, by, allowed):
        """Penyetuju mengoreksi arti. Arti baru tetap wajib lolos allowlist; status kembali kandidat."""
        if any(r["metrik"] for r in self._run("SELECT metrik FROM memory_istilah WHERE id=?", (entry_id,))):
            raise ValueError("Sinonim metrik tidak dikoreksi di sini. Nonaktifkan, lalu setujui metrik yang benar.")
        meaning = " ".join(str(meaning).lower().split())
        if not TERM_RE.fullmatch(meaning) or not set(meaning.split()) <= allowed:
            raise ValueError("Arti baru harus memakai kata yang dikenal sistem.")
        if not self._run("UPDATE memory_istilah SET arti=?, status='kandidat', diputuskan=?, oleh=? WHERE id=?",
                         (meaning, time.time(), by, entry_id)):
            raise ValueError("Istilah tidak ditemukan.")
        self._run("DELETE FROM memory_istilah_suara WHERE id_istilah=?", (entry_id,))

    def delete_term(self, entry_id):
        self._run("DELETE FROM memory_istilah_suara WHERE id_istilah=?", (entry_id,))
        return self._run("DELETE FROM memory_istilah WHERE id=?", (entry_id,))

    def decide(self, entry_id, approve, by):
        if not self._run("UPDATE memory_global SET status=?, diputuskan=?, oleh=? WHERE id=?",
                         ("disetujui" if approve else "ditolak", time.time(), by, entry_id)):
            raise ValueError("Usulan tidak ditemukan.")
