"""Halaman chat untuk uji coba. Jalankan: python src/web.py

Memakai Runner yang sama dengan CLI. Runner dibuat ulang tiap pertanyaan, jadi perubahan di
metric_registry.yaml, allowlist.yaml, atau config.yaml langsung terpakai tanpa mulai ulang.

Tidak ada login: pengguna dipilih di halaman, hanya untuk keperluan uji.
Secara bawaan hanya bisa dibuka dari komputer ini; lihat opsi --host.
"""
import argparse
import json
import sqlite3
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from cache import PatternCache
from chat_store import ChatStore, export_markdown
import synonym
from access import Access
from common import ROOT, StageStop, load_config, load_registry
from dictionary import BusinessDictionary
from llm_adapter import billed, call_llm
from memory import Memory
from runner import Runner
from trace import HIDDEN, STAGES, Trace

MAX_BODY = 20_000
MAX_QUESTION = 300
AUDIT_PATH = ROOT / "data/audit.db"
LOCAL_HOSTS = {"127.0.0.1", "localhost"}
DEFINITION_FIELDS = ("id", "nama", "sinonim", "deskripsi", "cara_hitung", "sifat_waktu", "satuan", "dimensi_berlaku",
                     "status", "versi", "grup_akses", "pemilik_bisnis", "laporan_acuan")


def without_llm(payload_json, config, meta=None):
    raise StageStop("Mode tanpa LLM: alur dihentikan sebelum pemanggilan. Lihat tahap 1-4.", "tanpa_llm")


def read_log(run_id):
    if not AUDIT_PATH.exists():
        return []
    with closing(sqlite3.connect(AUDIT_PATH)) as con:
        return [json.loads(r[0]) for r in con.execute(
            "SELECT catatan FROM audit_log WHERE run_id=? ORDER BY rowid", (run_id,))]


def add_render_time(run_id, ms):
    """Grafik digambar di browser setelah log tersimpan, jadi waktunya disusulkan ke catatan 8a."""
    with closing(sqlite3.connect(AUDIT_PATH)) as con, con:
        con.execute("UPDATE audit_log SET catatan = json_set(catatan, '$.detail.\"waktu render\"', ?)"
                    " WHERE run_id=? AND tahap='8a'", (f"{ms:.1f} ms", run_id))


def measure(trace, answer, seconds, price):
    """Angka per pertanyaan. `ms_server` tanpa waktu tunggu user."""
    stages = {r["tahap"]: r for r in trace.records}
    llm = stages[5]
    called = llm["status"] in ("OK", "GAGAL") and "sumber" not in llm["detail"]
    calls = llm["detail"].get("jumlah panggilan", 1) if called else 0
    tokens = billed(llm["detail"]) if called else (0, 0)
    stopped = next((r["nama"] for r in trace.records if r["status"] in ("DITOLAK", "GAGAL")), None)
    units = tokens[0] * price["pengali_masuk"] + tokens[1] * price["pengali_keluar"]
    rate = price["rupiah_per_juta_unit"]
    return {"ms_server": round(seconds * 1000, 1), "ms_llm": llm["ms"] if called else 0,
            "token_masuk": tokens[0], "token_keluar": tokens[1], "panggilan_llm": calls,
            "rupiah": round(units * rate / 1e6, 3) if rate else None,
            "sumber": answer.get("sumber") or ("LLM" if called else "lokal"), "berhenti_di": stopped,
            "bertanya": answer["status"] == "klarifikasi"}


class App:
    """Semua aksi halaman. ValueError = permintaan salah (HTTP 400)."""

    def __init__(self, llm=call_llm):
        self.llm = llm
        config = load_config()
        self.store = ChatStore(config["chat_path"])
        self.running = {}   # kode permintaan -> Trace, untuk menampilkan tahap yang sedang jalan
        self.originals = {}  # id pesan -> pertanyaan asli, hanya di memori saat masking aktif

    @staticmethod
    def user(user_id):
        user = next((u for u in load_config()["pengguna"] if u["id"] == user_id), None)
        if not user:
            raise ValueError("Pengguna tidak dikenal.")
        return user

    @staticmethod
    def memory():
        return Memory(load_config()["memory"], load_registry())

    # --- baca ---------------------------------------------------------------------------------

    def info(self, query):
        config = load_config()
        return {"model": list(config["llm"]["model_pilihan"]), "model_bawaan": config["llm"]["model"],
                "pengguna": config["pengguna"], "tanggal_acuan": str(config["tanggal_acuan"]),
                "batas_tanya": MAX_QUESTION, "batas_persen_bertanya": config["klarifikasi"]["batas_persen"],
                "masking": config["log_masking"],
                # Rumus SQL sengaja tidak ikut: hanya tampil di log teknis.
                "metrik": [{k: m[k] for k in DEFINITION_FIELDS} for m in load_registry()["metrik"]]}

    def sessions(self, query):
        self.user(query.get("pengguna"))
        return self.store.sessions(query["pengguna"])

    def session(self, query):
        session = self.store.session(query.get("id"))
        memory = self.memory().listing(session["user_id"])
        return {"sesi": session, "pesan": self.store.messages(session["id"]),
                "statistik": self.store.stats(session["id"]) | {"entri_memory": len(memory["entri"])}}

    def log(self, query):
        return read_log(query.get("id", ""))

    def progress(self, query):
        trace = self.running.get(query.get("kode"))
        done = trace.last if trace else 0
        return {"tahap": STAGES[min(done, len(STAGES) - 1)], "nomor": min(done + 1, len(STAGES))}

    def memory_list(self, query):
        self.user(query.get("pengguna"))
        return self.memory().listing(query["pengguna"])

    def proposals(self, query):
        return self.memory().proposals()

    def synonyms(self, query):
        return self.memory().synonyms()

    def summary(self, query):
        """Halaman Uji: kecepatan semua sesi dan hasil evaluasi yang tersimpan."""
        results = []
        for path in sorted((ROOT / "eval").glob("hasil_*.json"), reverse=True):
            data = json.loads(path.read_text(encoding="utf-8"))
            results.append({"berkas": path.name, "waktu": data["waktu"], "model": data["model"],
                            "data": data.get("data", "mini"), "ulang": bool(data.get("balasan_dari")),
                            "ringkasan": data["ringkasan"]})
        return {"kecepatan": self.store.stats(), "evaluasi": results}

    def download(self, query):
        session = self.store.session(query.get("id"))
        messages = self.store.messages(session["id"])
        logs = {m["run_id"]: read_log(m["run_id"]) for m in messages}
        if query.get("format") == "jsonl":
            return "jsonl", "".join(json.dumps(r, ensure_ascii=False) + "\n" for m in messages for r in logs[m["run_id"]])
        return "md", export_markdown(session, messages, logs)

    # --- ubah ---------------------------------------------------------------------------------

    def create_session(self, data):
        return self.store.create(self.user(data.get("pengguna"))["id"])

    def change_session(self, data):
        session = self.store.session(data.get("id"))
        if "nama" in data:
            self.store.rename(session["id"], data["nama"])
        if "opsi" in data:
            allowed = {"tanpa_llm": bool, "tanpa_cache": bool, "tanpa_memory": bool, "model": str}
            options = data["opsi"]
            if not isinstance(options, dict) or any(type(v) is not allowed.get(k) for k, v in options.items()):
                raise ValueError("Pengaturan sesi tidak dikenal.")
            if options.get("model") and options["model"] not in load_config()["llm"]["model_pilihan"]:
                raise ValueError("Model tidak dikenal.")
            self.store.set_options(session["id"], session["opsi"] | options)
        return self.store.session(session["id"])

    def delete_session(self, data):
        self.store.delete(self.store.session(data.get("id"))["id"])
        return {"ok": True}

    def ask(self, data):
        question = data.get("pertanyaan")
        if not isinstance(question, str) or not question.strip():
            raise ValueError("Tulis pertanyaannya dulu.")
        if len(question) > MAX_QUESTION:
            raise ValueError(f"Pertanyaan maksimal {MAX_QUESTION} karakter.")
        session = self.store.session(data.get("sesi"))
        answer, trace, sizes = self._process(session, question, data.get("kode"))
        return self._save(session, question, question, answer, trace, sizes)

    def choose(self, data):
        """User memilih opsi pertanyaan balik, atau mengklik salah satu 'Apakah maksudmu'."""
        message = self.store.message(data.get("pesan"))
        session, answer, option = self.store.session(message["session_id"]), message["jawaban"], data.get("pilihan")
        question = self.originals.get(message["id"]) or message["proses"]
        if question is None:
            raise ValueError("Pertanyaan asli tidak disimpan (masking aktif). Tulis ulang pertanyaannya.")
        waited = max(0, data["tunggu_ms"]) if isinstance(data.get("tunggu_ms"), (int, float)) else 0
        if answer["status"] == "klarifikasi":
            labels = {o["id"]: o["label"] for o in answer["klarifikasi"]["opsi"]}
            if option not in labels:
                raise ValueError("Pilihan tidak ada di daftar.")
            choice = {"jenis": answer["klarifikasi"]["jenis"], "pilihan": option, "label": labels[option],
                      "sumber": "klarifikasi", "tunggu_ms": waited}
            self.store.claim_choice(message["id"], {"pilihan": option, "label": labels[option], "tunggu_ms": waited})
            answer, trace, sizes = self._process(session, question, data.get("kode"), choice)
            before = message["ukuran"]
            # Waktu sistem = proses sebelum bertanya + proses setelah dipilih. Waktu tunggu user terpisah.
            sizes["ms_sebelum"] = before.get("ms_total", before["ms_server"])
            sizes["ms_server"] = round(sizes["ms_server"] + before["ms_server"], 1)
            for key in ("ms_llm", "token_masuk", "token_keluar", "panggilan_llm"):
                sizes[key] += before[key]
            sizes["rupiah"] = round((sizes["rupiah"] or 0) + (before["rupiah"] or 0), 3)
            sizes |= {"bertanya": True, "tunggu_ms": waited}
            self.store.resolve(message["id"], trace.run_id, self._mask(answer), sizes)
            return self._result(message["id"], answer, trace)
        if option not in answer.get("alternatif_id", []):
            raise ValueError("Pilihan tidak ada di daftar.")
        label = answer["alternatif"][answer["alternatif_id"].index(option)]
        choice = {"jenis": "metrik", "pilihan": option, "label": label, "sumber": "alternatif_diklik",
                  "tunggu_ms": waited}
        answer, trace, sizes = self._process(session, question, data.get("kode"), choice)
        return self._save(session, f"Maksud saya: {label}", question, answer, trace, sizes)

    def _process(self, session, question, code, choice=None):
        config, user, options = load_config(), self.user(session["user_id"]), session["opsi"]
        config["llm"]["model"] = options.get("model") or config["llm"]["model"]
        config["biaya"] |= config["llm"]["model_pilihan"][config["llm"]["model"]]
        use_llm = not options.get("tanpa_llm")
        config["cache"]["pola_aktif"] = use_llm and not options.get("tanpa_cache")
        memory = None if options.get("tanpa_memory") or not use_llm else self.memory()
        trace = Trace("silent", masking=config["log_masking"])
        if isinstance(code, str):
            self.running[code] = trace
        start = time.perf_counter()
        try:
            runner = Runner(config, llm=self.llm if use_llm else without_llm, memory=memory)
            answer = runner.run(question, trace, user["grup"], user["id"], choice)
        finally:
            self.running.pop(code, None)
        return answer, trace, measure(trace, answer, time.perf_counter() - start, config["biaya"])

    @staticmethod
    def _mask(answer):
        """Yang disimpan saat masking aktif: tanpa tabel dan tanpa teks yang memuat nilai asli."""
        if not load_config()["log_masking"]:
            return answer
        keep = {k: answer[k] for k in ("status", "alternatif", "alternatif_id", "metrik", "sumber", "kunci") if k in answer}
        if answer["status"] == "klarifikasi":
            keep["klarifikasi"] = {"jenis": answer["klarifikasi"]["jenis"], "opsi": [
                {"id": o["id"], "label": f"Pilihan {n}"} for n, o in enumerate(answer["klarifikasi"]["opsi"], 1)]}
        return keep | {"pesan": f"Jawaban tidak disimpan {HIDDEN}"}

    def _save(self, session, shown, processed, answer, trace, sizes):
        if load_config()["log_masking"]:
            name = f"{HIDDEN} {trace.run_id}"
            key = self.store.add(session, trace.run_id, name, None, self._mask(answer), sizes)
            self.originals[key] = processed
        else:
            key = self.store.add(session, trace.run_id, shown, processed, answer, sizes)
        return self._result(key, answer, trace)

    def _result(self, key, answer, trace):
        # User yang bertanya tetap melihat jawaban utuh; yang disamarkan hanya yang tersimpan.
        return {"pesan": self.store.message(key) | {"jawaban": answer}, "log": trace.records}

    def browser_time(self, data):
        ms = data.get("ms")
        if isinstance(ms, bool) or not isinstance(ms, (int, float)) or not 0 <= ms < 600_000:
            raise ValueError("Waktu tidak sah.")
        render = data.get("grafik_ms")
        if isinstance(render, bool) or not isinstance(render, (int, float, type(None))):
            raise ValueError("Waktu render tidak sah.")
        sizes = self.store.set_browser_time(data.get("pesan"), ms, render)
        if render is not None:
            add_render_time(self.store.message(data["pesan"])["run_id"], render)
        return {"ukuran": sizes}

    def mark_wrong(self, data):
        message = self.store.message(data.get("pesan"))
        self.store.mark_wrong(message["id"], data.get("alasan", ""))
        keys = message["jawaban"].get("kunci")
        if keys:
            user = self.store.session(message["session_id"])["user_id"]
            memory = self.memory()
            for key in {keys["memory"], keys.get("memory_lama", keys["memory"])}:
                memory.deactivate(user, key, "salah")
            memory.forget_choice(user, keys["pilihan"])
            for word, metric_id in keys.get("sinonim") or []:  # klik saran sinonim tidak lagi jadi bukti
                memory.forget_synonym(user, word, metric_id)
            if keys.get("istilah"):  # istilah kandidat yang dipakai jawaban ini ikut ditandai salah
                config = load_config()
                memory.vote(user, keys["istilah"], "salah", self.user(user)["grup"], config["datamart"]["nama"])
            if keys["pola"]:  # tanpa ini, jawaban keliru yang sama muncul lagi dari cache
                config = load_config()["cache"]
                PatternCache(config["pola_path"], config["pola_hari"]).delete(keys["pola"])
        return {"ok": True}

    def clear_cache(self, data):
        config = load_config()["cache"]
        return {"dihapus": PatternCache(config["pola_path"], config["pola_hari"]).clear()}

    def change_memory(self, data):
        user, memory, action = self.user(data.get("pengguna"))["id"], self.memory(), data.get("aksi")
        if action == "hapus":
            memory.delete(user, data.get("jenis"), data.get("kunci"))
        elif action == "hapus_semua":
            for kind in ("entri", "pilihan", "istilah"):
                memory.delete(user, kind)
        elif action == "usulkan":
            memory.propose(user, data.get("kunci"))
        elif action == "istilah":
            memory.add_term(user, data.get("istilah", ""), data.get("metrik"), Runner(load_config()).sanitizer.vocabulary)
        else:
            raise ValueError("Aksi tidak dikenal.")
        return memory.listing(user)

    def terms(self, query):
        """Daftar memory istilah. Hanya penyetuju (isi berupa kata umum dan id pengusul, tanpa nilai data)."""
        user = self.user(query.get("pengguna"))
        if not user.get("penyetuju"):
            raise ValueError("Hanya penyetuju yang boleh melihat daftar memory istilah.")
        memory = self.memory()
        return {"istilah": memory.lexicon_listing(), "calon_sinonim": memory.synonyms(with_status=True),
                "saran_konfirmasi": load_config()["istilah_baru"]["saran_konfirmasi"]}

    def change_term(self, data):
        """User: suara benar/salah untuk istilah di jawabannya. Penyetuju: setujui, nonaktifkan, koreksi, hapus."""
        config, user, memory = load_config(), self.user(data.get("pengguna")), self.memory()
        action = data.get("aksi")
        if action == "suara":
            message = self.store.message(data.get("pesan"))
            if self.store.session(message["session_id"])["user_id"] != user["id"]:
                raise ValueError("Hanya pemilik pertanyaan yang boleh menilai istilahnya.")
            terms = (message["jawaban"].get("kunci") or {}).get("istilah") or []
            if not terms:
                raise ValueError("Jawaban ini tidak memakai istilah dari memory.")
            memory.vote(user["id"], terms, data.get("suara"), user["grup"], config["datamart"]["nama"])
            return {"ok": True}
        if not user.get("penyetuju"):
            raise ValueError("Hanya penyetuju yang boleh mengubah memory istilah.")
        if action in ("setujui_sinonim", "tolak_sinonim"):
            term, metric_id = data.get("istilah"), data.get("metrik")
            if not isinstance(term, str) or not isinstance(metric_id, str):
                raise ValueError("Istilah dan metrik wajib diisi.")
            if action == "tolak_sinonim":
                memory.reject_synonym(term, metric_id)
            else:
                sanitizer = Runner(config).sanitizer
                memory.approve_synonym(term, metric_id, user["id"], config["datamart"]["nama"],
                                       lambda word: synonym.eligible(word, sanitizer))
            return self.terms({"pengguna": user["id"]})
        entry = data.get("id")
        if not isinstance(entry, int) or isinstance(entry, bool):
            raise ValueError("Id istilah tidak sah.")
        if action == "koreksi":
            memory.correct_term(entry, data.get("arti", ""), user["id"], Runner(config).sanitizer.allowed)
        elif action == "hapus":
            memory.delete_term(entry)
        else:
            memory.decide_term(entry, action, user["id"])
        return self.terms({"pengguna": user["id"]})

    def refresh_dictionary(self, data):
        """Refresh kamus bisnis manual. Hanya admin (config autentikasi.admin)."""
        config = load_config()
        user = self.user(data.get("pengguna"))
        try:
            return BusinessDictionary.get(config).refresh(user["id"], Access(config))
        except PermissionError as error:
            raise ValueError(str(error)) from error

    def decide(self, data):
        user = self.user(data.get("pengguna"))
        if not user.get("penyetuju"):
            raise ValueError("Hanya Squad Reporting yang boleh menyetujui memory global.")
        self.memory().decide(data.get("id"), data.get("setuju") is True, user["id"])
        return self.memory().proposals()


GET = {"/api/info": App.info, "/api/sesi": App.sessions, "/api/sesi/isi": App.session, "/api/log": App.log,
       "/api/progres": App.progress, "/api/memory": App.memory_list, "/api/usulan": App.proposals, "/api/sinonim": App.synonyms,
       "/api/uji": App.summary, "/api/istilah": App.terms}
POST = {"/api/sesi/buat": App.create_session, "/api/sesi/ubah": App.change_session,
        "/api/sesi/hapus": App.delete_session, "/api/tanya": App.ask, "/api/pilih": App.choose,
        "/api/waktu": App.browser_time, "/api/salah": App.mark_wrong, "/api/cache/hapus": App.clear_cache,
        "/api/memory": App.change_memory, "/api/usulan": App.decide, "/api/istilah": App.change_term,
        "/api/kamus/refresh": App.refresh_dictionary}


class Handler(BaseHTTPRequestHandler):
    def _send(self, status, body, content_type="application/json", filename=None):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False, default=str).encode()
        self.send_response(status)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; img-src 'self' data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                         "frame-ancestors 'none'")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(data)

    def _allowed(self):
        """Cegah situs lain di browser memakai halaman ini (DNS rebinding) saat mode lokal."""
        host = urlsplit(f"//{self.headers.get('Host', '')}").hostname
        if self.server.local_only and host not in LOCAL_HOSTS:
            self._send(403, {"error": "Alamat tidak diizinkan."})
            return False
        return True

    def _answer(self, action):
        try:
            self._send(200, action())
        except ValueError as error:
            self._send(400, {"error": str(error)})
        except Exception as error:  # mis. YAML sedang salah format saat diedit
            self._send(500, {"error": f"{type(error).__name__}: {error}"})

    def do_GET(self):
        if not self._allowed():
            return
        url = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        app = self.server.app
        if url.path == "/":
            self._send(200, (ROOT / "web/index.html").read_bytes(), "text/html")
        elif url.path == "/favicon.ico":
            self._send(200, b"", "image/x-icon")
        elif url.path == "/api/unduh":
            try:
                kind, text = app.download(query)
                self._send(200, text.encode(), "text/plain", f"log_sesi_{query['id']}.{kind}")
            except ValueError as error:
                self._send(400, {"error": str(error)})
        elif url.path in GET:
            self._answer(lambda: GET[url.path](app, query))
        else:
            self._send(404, {"error": "Tidak ditemukan."})

    def do_POST(self):
        if not self._allowed():
            return
        if self.path not in POST:
            return self._send(404, {"error": "Tidak ditemukan."})
        # Wajib JSON: browser tidak bisa mengirimnya dari situs lain tanpa izin.
        if self.headers.get_content_type() != "application/json":
            return self._send(415, {"error": "Kirim sebagai JSON."})

        def action():
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= MAX_BODY:
                raise ValueError("Ukuran permintaan tidak sesuai.")
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError("Isi permintaan harus objek JSON.")
            return POST[self.path](self.server.app, data)
        self._answer(action)

    def log_message(self, *args):
        pass  # sudah tercatat di audit_log


def make_server(host, port, llm=call_llm):
    server = ThreadingHTTPServer((host, port), Handler)
    server.local_only = host in LOCAL_HOSTS
    server.app = App(llm)
    return server


def main():
    parser = argparse.ArgumentParser(description="Halaman chat tanya-jawab data mart")
    parser.add_argument("--host", default="127.0.0.1",
                        help="0.0.0.0 = bisa dibuka komputer lain di jaringan, TANPA login")
    parser.add_argument("--port", type=int, default=8600)
    args = parser.parse_args()
    server = make_server(args.host, args.port)
    print(f"Buka http://localhost:{args.port}  (Ctrl+C untuk berhenti)")
    if not server.local_only:
        print("PERINGATAN: siapa pun di jaringan bisa bertanya memakai kuota LLM Anda dan melihat semua sesi.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
