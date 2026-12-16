"""Penyimpanan sesi chat, statistik kecepatan, dan ekspor log sesi.

Log 8 tahap tidak disalin ke sini; pesan hanya menyimpan run_id, isinya dibaca dari audit_log.
"""
import json
import math
import sqlite3
import statistics
import uuid
from contextlib import closing
from datetime import datetime

from common import ROOT
from trace import format_cell

TABLES = """
CREATE TABLE IF NOT EXISTS session (id TEXT PRIMARY KEY, user_id TEXT, nama TEXT, opsi TEXT, dibuat TEXT, aktif TEXT);
CREATE TABLE IF NOT EXISTS message (id INTEGER PRIMARY KEY, session_id TEXT, waktu TEXT, run_id TEXT, pertanyaan TEXT,
  proses TEXT, jawaban TEXT, ukuran TEXT, pilihan TEXT, salah TEXT);
CREATE INDEX IF NOT EXISTS idx_message_session ON message (session_id);
"""
LOCAL_SOURCES = {"cache pola", "cache jawaban", "memory personal", "memory global", "lokal", "kamus lokal"}


def now():
    return datetime.now().isoformat(timespec="milliseconds")


class ChatStore:
    def __init__(self, path):
        self.path = ROOT / path
        with closing(sqlite3.connect(self.path)) as con:
            con.executescript(TABLES)

    def _run(self, sql, params=()):
        with closing(sqlite3.connect(self.path, timeout=10)) as con, con:
            con.row_factory = sqlite3.Row
            cursor = con.execute(sql, params)
            if cursor.description:
                return [dict(row) for row in cursor.fetchall()]
            return cursor.lastrowid if sql.startswith("INSERT") else cursor.rowcount

    # --- sesi ---------------------------------------------------------------------------------

    def create(self, user):
        key = uuid.uuid4().hex[:12]
        self._run("INSERT INTO session VALUES (?,?,?,?,?,?)", (key, user, "Sesi baru", "{}", now(), now()))
        return self.session(key)

    def session(self, key):
        rows = self._run("SELECT * FROM session WHERE id=?", (key,))
        if not rows:
            raise ValueError("Sesi tidak ditemukan.")
        return rows[0] | {"opsi": json.loads(rows[0]["opsi"])}

    def sessions(self, user):
        return self._run("SELECT s.id, s.nama, s.aktif, COUNT(m.id) jumlah FROM session s LEFT JOIN message m"
                         " ON m.session_id = s.id WHERE s.user_id=? GROUP BY s.id ORDER BY s.aktif DESC", (user,))

    def rename(self, key, name):
        name = " ".join(str(name).split())[:80]
        if not name:
            raise ValueError("Nama sesi tidak boleh kosong.")
        self._run("UPDATE session SET nama=? WHERE id=?", (name, key))

    def set_options(self, key, options):
        self._run("UPDATE session SET opsi=? WHERE id=?", (json.dumps(options), key))

    def delete(self, key):
        self._run("DELETE FROM message WHERE session_id=?", (key,))
        self._run("DELETE FROM session WHERE id=?", (key,))

    # --- pesan --------------------------------------------------------------------------------

    def add(self, session, run_id, shown, processed, answer, sizes):
        if session["nama"] == "Sesi baru":
            self.rename(session["id"], shown if len(shown) <= 40 else shown[:39] + "…")
        self._run("UPDATE session SET aktif=? WHERE id=?", (now(), session["id"]))
        return self._run("INSERT INTO message (session_id, waktu, run_id, pertanyaan, proses, jawaban, ukuran)"
                         " VALUES (?,?,?,?,?,?,?)", (session["id"], now(), run_id, shown, processed,
                                                     json.dumps(answer, ensure_ascii=False), json.dumps(sizes)))

    def message(self, key):
        rows = self._run("SELECT * FROM message WHERE id=?", (key,))
        if not rows:
            raise ValueError("Pesan tidak ditemukan.")
        return self._decode(rows[0])

    def messages(self, session_id):
        return [self._decode(r) for r in self._run("SELECT * FROM message WHERE session_id=? ORDER BY id",
                                                   (session_id,))]

    @staticmethod
    def _decode(row):
        return row | {k: json.loads(row[k]) for k in ("jawaban", "ukuran", "pilihan", "salah") if row[k]}

    def claim_choice(self, key, choice):
        """Catat pilihan user. Salah bila sudah pernah memilih (mis. tombol diklik dua kali)."""
        if not self._run("UPDATE message SET pilihan=? WHERE id=? AND pilihan IS NULL",
                         (json.dumps(choice, ensure_ascii=False), key)):
            raise ValueError("Pertanyaan ini sudah dijawab.")

    def resolve(self, key, run_id, answer, sizes):
        self._run("UPDATE message SET run_id=?, jawaban=?, ukuran=? WHERE id=?",
                  (run_id, json.dumps(answer, ensure_ascii=False), json.dumps(sizes), key))

    def mark_wrong(self, key, reason):
        self._run("UPDATE message SET salah=? WHERE id=?",
                  (json.dumps({"alasan": str(reason)[:300], "waktu": now()}, ensure_ascii=False), key))

    def set_browser_time(self, key, ms, render=None):
        """Waktu dari tombol kirim sampai tabel tampil, diukur browser. Hanya dicatat sekali per proses."""
        sizes = self.message(key)["ukuran"]
        if "ms_total" not in sizes:
            sizes["ms_total"] = round(sizes.get("ms_sebelum", 0) + ms, 1)
            if render is not None:
                sizes["ms_grafik"] = round(render, 1)
            self._run("UPDATE message SET ukuran=? WHERE id=?", (json.dumps(sizes), key))
        return sizes

    # --- statistik ----------------------------------------------------------------------------

    def stats(self, session_id=None):
        rows = self._run("SELECT pilihan, jawaban, ukuran FROM message" + (" WHERE session_id=?" if session_id else ""),
                         (session_id,) if session_id else ())
        items = [(json.loads(r["ukuran"]), json.loads(r["jawaban"]), r["pilihan"]) for r in rows]
        total = len(items)
        times = [total_ms(size) for size, _, _ in items]
        llm = [total_ms(size) for size, _, _ in items if size["sumber"] == "LLM"]
        local = [total_ms(size) for size, _, _ in items if size["sumber"] in LOCAL_SOURCES]
        stopped = {}
        for size, _, _ in items:
            if size.get("berhenti_di"):
                stopped[size["berhenti_di"]] = stopped.get(size["berhenti_di"], 0) + 1
        asked = sum(bool(size.get("bertanya")) for size, _, _ in items)
        memory = sum(size["sumber"].startswith("memory") for size, _, _ in items)
        cached = sum(size["sumber"].startswith("cache") for size, _, _ in items)
        return {"pertanyaan": total, "dari_cache": cached, "dari_memory": memory, "llm_dihemat": cached + memory,
                "ditolak_per_tahap": stopped, "bertanya_balik": asked,
                "persen_bertanya": round(100 * asked / total, 1) if total else 0,
                "semua": spread(times), "jalur_llm": spread(llm), "jalur_lokal": spread(local),
                "token_masuk": sum(size["token_masuk"] for size, _, _ in items),
                "token_keluar": sum(size["token_keluar"] for size, _, _ in items),
                "rupiah": round(sum(size["rupiah"] or 0 for size, _, _ in items), 2)}


def total_ms(size):
    return size.get("ms_total", size["ms_server"])


def spread(values):
    if not values:
        return None
    return {"n": len(values), "rata": round(statistics.mean(values)), "p50": round(statistics.median(values)),
            "p95": round(sorted(values)[math.ceil(0.95 * len(values)) - 1])}


def export_markdown(session, messages, logs):
    """Log sesi dalam format yang mudah dibaca orang atau AI pemeriksa."""
    lines = [f"# Log sesi: {session['nama']}", "", f"Pengguna: {session['user_id']}. Dibuat {session['dibuat'][:16]}.",
             "", "| No | Waktu | Pertanyaan | Hasil | Sumber | Total |", "|---|---|---|---|---|---|"]
    for number, item in enumerate(messages, 1):
        size = item["ukuran"]
        result = f"berhenti di {size['berhenti_di']}" if size.get("berhenti_di") else item["jawaban"]["status"]
        lines.append(f"| {number} | {item['waktu'][11:19]} | {item['pertanyaan'].replace('|', '/')} | {result} |"
                     f" {size['sumber']} | {total_ms(size) / 1000:.2f} detik |")
    for number, item in enumerate(messages, 1):
        lines += ["", f"## {number}. {item['pertanyaan']}", "", item["jawaban"]["pesan"], ""]
        if item["salah"]:
            lines += [f"**Ditandai salah oleh user.** {item['salah']['alasan']}", ""]
        for record in logs[item["run_id"]]:
            lines.append(f"**[{record['tahap']}/8] {record['nama']}: {record['status']}** ({record['ms']} ms)"
                         + (f" - {record['alasan']}" if record["alasan"] else ""))
            lines.append("")
            for key, value in record["detail"].items():
                lines += _block(key, value)
    return "\n".join(lines) + "\n"


def _block(key, value):
    if value in (None, "", [], {}):
        return []
    if isinstance(value, dict) and set(value) == {"kolom", "baris"}:
        rows = ["| " + " | ".join(map(format_cell, row)) + " |" for row in value["baris"]]
        return [f"{key}:", "", "| " + " | ".join(value["kolom"]) + " |", "|" + "---|" * len(value["kolom"]), *rows, ""]
    if isinstance(value, (dict, list)):
        return [f"{key}:", "", "```json", json.dumps(value, ensure_ascii=False, indent=1), "```", ""]
    if "\n" in str(value) or len(str(value)) > 200:
        return [f"{key}:", "", "```", str(value), "```", ""]
    return [f"- {key}: {value}", ""]
