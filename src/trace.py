"""Satu pencatat untuk semua log: layar, tabel audit_log, dan (opsional) file jsonl.

Semua tujuan menerima catatan yang sama dari `_emit`, jadi yang tampil = yang tersimpan.
"""
import json
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from datetime import datetime

from rich.console import Console, Group
from rich.json import JSON
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from common import ROOT, StageStop

STAGES = ["INPUT", "SANITIZER", "FILTER", "PAYLOAD", "LLM", "VALIDASI", "SQL", "HASIL"]
SUB_STAGES = {"5a": "KLARIFIKASI", "8a": "GRAFIK"}
COLORS = {"OK": "green", "DITOLAK": "yellow", "GAGAL": "red", "DILEWATI": "bright_black"}

HIDDEN = "[disamarkan]"
# Hanya isi berikut yang boleh tampil saat masking aktif. Tahap 3-6 tidak memuat nilai asli.
SAFE_KEYS = {1: {"grup user", "pengguna"}, 2: set(), "8a": {"tipe", "aturan", "pilihan tipe", "jumlah titik", "Top N", "waktu render"},
             "5a": {"pemicu", "sumber pilihan", "waktu tunggu user"}, 7: {"SQL dari template"},
             8: {"sumber", "jumlah baris", "waktu query", "total waktu", "perkiraan biaya"}}


def mask(record):
    """Salinan catatan tanpa nilai asli. Memakai daftar yang boleh, supaya isi baru otomatis tertutup."""
    number, detail = record["tahap"], record["detail"]
    record = dict(record)
    if number in SAFE_KEYS:
        record["detail"] = {k: v if k in SAFE_KEYS[number] else HIDDEN for k, v in detail.items()}
    if number == 2:
        # Kata yang ditolak bisa berupa nama orang, jadi pertanyaannya hanya tampil bila lolos.
        if record["status"] == "OK":
            record["detail"]["pertanyaan berplaceholder"] = detail["pertanyaan berplaceholder"]
        names = detail.get("peta placeholder (lokal, TIDAK dikirim)", {})
        record["detail"]["peta placeholder (lokal, TIDAK dikirim)"] = dict.fromkeys(names, HIDDEN)
        if record["alasan"]:
            record["alasan"] = f"Pertanyaan ditolak sanitizer, rinciannya {HIDDEN}"
    if record["status"] == "GAGAL":
        record["alasan"] = record["alasan"].split(":")[0]
    return record


def format_cell(value):
    """Angka gaya Indonesia: 1.234.567 atau 12,5."""
    if value is None:
        return "-"
    if isinstance(value, float):
        text = f"{value:,.2f}".rstrip("0").rstrip(".")
    elif isinstance(value, int):
        text = f"{value:,}"
    else:
        return str(value)
    return text.translate(str.maketrans(",.", ".,"))


def result_table(data):
    table = Table()
    for name in data["kolom"]:
        table.add_column(name, justify="right" if name.startswith("nilai") else "left")
    for row in data["baris"]:
        table.add_row(*map(format_cell, row))
    return table


class Trace:
    def __init__(self, mode="full", json_log=False, audit_path="data/audit.db", console=None, masking=False):
        self.masking = masking
        self.mode = mode                      # full | quiet | silent
        self.run_id = uuid.uuid4().hex[:12]
        self.console = console or Console()
        self.records = []
        self.last = 0  # nomor tahap terakhir; sub-langkah 5a dan 8a tidak dihitung
        self.json_path = ROOT / "logs" / f"{datetime.now():%Y-%m-%d}.jsonl" if json_log else None
        self.audit_path = ROOT / audit_path

    @contextmanager
    def stage(self, number):
        """Jalankan satu tahap; kamus yang di-yield menjadi isi log tahap itu."""
        detail, start = {}, time.perf_counter()
        status, reason = "OK", None
        try:
            yield detail
        except StageStop as stop:
            status, reason = "DITOLAK", str(stop)
            raise
        except Exception as error:
            status, reason = "GAGAL", f"{type(error).__name__}: {error}"
            raise
        finally:
            self._emit(number, status, detail, reason, (time.perf_counter() - start) * 1000)

    def clarification(self, detail):
        """Sub-langkah 5a: apa yang ditanyakan, pilihannya, dan jawaban user."""
        self._emit("5a", "OK", detail, None, 0)

    def chart(self, detail):
        """Sub-langkah 8a: bentuk grafik yang dipilih. Tanpa label kategori, jadi aman saat masking."""
        self._emit("8a", "DILEWATI" if detail["tipe"] in ("angka", "tabel saja") else "OK", detail, None, 0)

    def late_call(self, number, facts):
        """Panggilan LLM cadangan yang baru selesai setelah jawaban dipakai: susulkan angka aslinya ke log."""
        for _ in range(50):  # catatan tahap 5 bisa saja belum tersimpan
            with closing(sqlite3.connect(self.audit_path, timeout=10)) as con, con:
                if con.execute("UPDATE audit_log SET catatan = json_set(catatan, ?, json(?)) WHERE run_id=? AND tahap=5",
                               (f'$.detail.panggilan[{number}]."angka asli (menyusul)"',
                                json.dumps(facts, ensure_ascii=False), self.run_id)).rowcount:
                    return
            time.sleep(0.1)

    def skip_rest(self, reason):
        self.skip_before(len(STAGES) + 1, reason)

    def skip_before(self, stop, reason):
        """Tandai semua tahap yang belum jalan sebelum nomor `stop` sebagai DILEWATI."""
        for number in range(self.last + 1, stop):
            self._emit(number, "DILEWATI", {}, reason, 0)

    def _emit(self, number, status, detail, reason, ms):
        record = {"waktu": datetime.now().isoformat(timespec="milliseconds"), "run_id": self.run_id,
                  "tahap": number, "nama": SUB_STAGES.get(number) or STAGES[number - 1], "status": status, "ms": round(ms, 1),
                  "alasan": reason, "detail": detail}
        if self.masking:
            record = mask(record)
        self.records.append(record)
        self.last = self.last if number in SUB_STAGES else number
        line = json.dumps(record, ensure_ascii=False)
        con = sqlite3.connect(self.audit_path)
        with con:
            con.execute("CREATE TABLE IF NOT EXISTS audit_log (waktu TEXT, run_id TEXT, tahap INTEGER, "
                        "nama TEXT, status TEXT, ms REAL, catatan TEXT)")
            con.execute("INSERT INTO audit_log VALUES (?,?,?,?,?,?,?)",
                        (record["waktu"], self.run_id, number, record["nama"], status, record["ms"], line))
        con.close()
        if self.json_path:
            self.json_path.parent.mkdir(exist_ok=True)
            with self.json_path.open("a", encoding="utf-8") as file:
                file.write(line + "\n")
        if self.mode != "silent":
            self._show(record)

    def _show(self, record):
        color = COLORS[record["status"]]
        head = Text.assemble((f"[{record['tahap']}/{len(STAGES)}] {record['nama']:<10}", "bold"),
                             (record["status"], f"bold {color}"), f"  {record['ms']:.1f} ms")
        if self.mode == "quiet" or record["status"] == "DILEWATI":
            if record["alasan"]:
                head.append(f"  {record['alasan']}", style=color)
            self.console.print(head)
            return
        grid = Table.grid(padding=(0, 2))
        grid.add_column(style="cyan", max_width=26)
        grid.add_column(overflow="fold")
        for key, value in record["detail"].items():
            if isinstance(value, dict) and set(value) == {"kolom", "baris"}:
                shown = result_table(value)
            elif isinstance(value, (dict, list)) and value:
                shown = JSON(json.dumps(value, ensure_ascii=False))
            else:
                shown = Text("-" if value in (None, "", [], {}) else str(value))
            grid.add_row(key, shown)
        body = [grid]
        if record["alasan"]:
            body.append(Text(f"Alasan: {record['alasan']}", style=color))
        self.console.print(Panel(Group(*body), title=head, title_align="left", border_style=color))
