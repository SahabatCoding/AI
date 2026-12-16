import http.client
import json
import threading

import pytest

import common
import seed
import web
from trace import Trace

REPLY = {"status": "ok", "metric": "outstanding_pinjaman", "group_by": ["cabang"], "filters": [], "time_grain": None}


class Client:
    def __init__(self, server, settings):
        self.server, self.settings = server, settings
        self.calls, self.reply = [], REPLY

    def raw(self, method, path, body=None, headers=None):
        con = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        con.request(method, path, json.dumps(body) if body is not None else None,
                    {"Content-Type": "application/json"} | (headers or {}))
        response = con.getresponse()
        text = response.read().decode()
        con.close()
        return response.status, json.loads(text) if "json" in response.getheader("Content-Type") else text

    def get(self, path):
        status, data = self.raw("GET", path)
        assert status == 200, data
        return data

    def post(self, path, expect=200, **body):
        status, data = self.raw("POST", path, body)
        assert status == expect, data
        return data

    def session(self, user="uji-1", **options):
        key = self.post("/api/sesi/buat", pengguna=user)["id"]
        if options:
            self.post("/api/sesi/ubah", id=key, opsi=options)
        return key

    def ask(self, session, question="outstanding per cabang"):
        return self.post("/api/tanya", sesi=session, pertanyaan=question)


@pytest.fixture
def client(db_path, tmp_path, monkeypatch):
    """Server sungguhan di port acak, dengan LLM palsu dan berkas data sementara."""
    original, settings = common.load_config, {}

    def config():
        cfg = original()
        cfg["database"]["path"] = str(db_path)
        cfg["cache"]["pola_path"] = str(tmp_path / "cache.db")
        cfg["memory"]["path"] = str(tmp_path / "memory.db")
        cfg["chat_path"] = str(tmp_path / "chat.db")
        return cfg | settings

    def fake_llm(payload_json, llm_config, meta=None):
        result.calls.append(llm_config["model"])
        meta.update({"token masuk": 1000, "token keluar": 50, "jumlah panggilan": 1})
        return json.dumps(result.reply)

    monkeypatch.setattr(web, "load_config", config)
    monkeypatch.setattr(web, "AUDIT_PATH", tmp_path / "audit.db")
    monkeypatch.setattr(web, "Trace", lambda *a, **k: Trace(*a, audit_path=tmp_path / "audit.db", **k))
    server = web.make_server("127.0.0.1", 0, llm=fake_llm)
    result = Client(server, settings)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield result
    server.shutdown()
    server.server_close()


def test_tanya_tersimpan_dan_log_satu_sumber(client):
    key = client.session()
    data = client.ask(key)
    message = data["pesan"]
    assert message["jawaban"]["status"] == "ok"
    assert len(message["jawaban"]["tabel"]["baris"]) == len(seed.BRANCHES)
    assert client.get(f"/api/log?id={message['run_id']}") == data["log"]
    saved = client.get(f"/api/sesi/isi?id={key}")
    assert saved["pesan"] == [message] and saved["sesi"]["nama"] == "outstanding per cabang"
    assert client.get("/api/sesi?pengguna=uji-1")[0]["jumlah"] == 1


def test_ukuran_dan_statistik(client):
    key = client.session()
    first, second = client.ask(key)["pesan"], client.ask(key)["pesan"]
    assert first["ukuran"]["sumber"] == "LLM" and first["ukuran"]["rupiah"] == round(1200 * 900 / 1e6, 3)
    assert second["ukuran"]["sumber"] == "memory personal" and second["ukuran"]["token_masuk"] == 0
    client.ask(key, "outstanding nasabah Budi Santoso")
    client.post("/api/waktu", pesan=first["id"], ms=2500)
    client.post("/api/waktu", pesan=first["id"], ms=9999)  # hanya yang pertama dicatat
    stats = client.get(f"/api/sesi/isi?id={key}")["statistik"]
    assert stats["pertanyaan"] == 3 and stats["dari_memory"] == 1 and stats["ditolak_per_tahap"] == {"SANITIZER": 1}
    assert stats["jalur_llm"] == {"n": 1, "rata": 2500, "p50": 2500, "p95": 2500} and stats["jalur_lokal"]["n"] == 2


def test_sesi_ganti_nama_hapus_dan_terpisah_antar_pengguna(client):
    key, other = client.session(), client.session("uji-2")
    client.ask(key)
    client.post("/api/sesi/ubah", id=key, nama="Uji saldo")
    assert [s["nama"] for s in client.get("/api/sesi?pengguna=uji-1")] == ["Uji saldo"]
    assert [s["id"] for s in client.get("/api/sesi?pengguna=uji-2")] == [other]
    client.post("/api/sesi/hapus", id=key)
    assert client.get("/api/sesi?pengguna=uji-1") == []
    assert client.raw("GET", f"/api/sesi/isi?id={key}")[0] == 400


def test_opsi_sesi(client):
    key = client.session(tanpa_llm=True)
    data = client.ask(key)
    assert data["pesan"]["jawaban"]["status"] == "tanpa_llm" and not client.calls
    assert data["log"][3]["status"] == "OK"
    key = client.session(tanpa_memory=True)
    assert [client.ask(key)["pesan"]["ukuran"]["sumber"] for _ in range(2)] == ["LLM", "cache pola"]
    assert client.post("/api/cache/hapus")["dihapus"] == 1
    assert client.ask(key)["pesan"]["ukuran"]["sumber"] == "LLM"
    key = client.session(tanpa_memory=True, tanpa_cache=True, model="deepseek-v4-pro")
    client.ask(key), client.ask(key)
    assert client.calls[-2:] == ["deepseek-v4-pro"] * 2


def test_grup_mengikuti_pengguna(client):
    client.reply = REPLY | {"metric": "rata_outstanding"}
    assert client.ask(client.session("uji-3"), "rata-rata outstanding per cabang")["pesan"]["jawaban"]["status"] == "ok"
    answer = client.ask(client.session("uji-4"), "rata-rata outstanding per cabang")["pesan"]["jawaban"]
    assert answer["status"] == "belum_ada_definisi"


PERIOD = REPLY | {"group_by": [], "filters": [{"dim": "periode", "op": "in", "values": ["{periode_1}"]}]}


def test_klarifikasi_satu_pesan_waktu_tunggu_terpisah(client):
    client.reply = PERIOD
    key = client.session()
    asked = client.ask(key, "outstanding dari juli 2026")["pesan"]
    assert asked["jawaban"]["status"] == "klarifikasi" and not client.calls
    client.post("/api/pilih", 400, pesan=asked["id"], pilihan="lain")
    done = client.post("/api/pilih", pesan=asked["id"], pilihan="sampai_acuan", tunggu_ms=60000)
    size = done["pesan"]["ukuran"]
    assert done["pesan"]["id"] == asked["id"] and done["pesan"]["jawaban"]["periode"] == ["1 Jul 2026 - 31 Des 2026"]
    assert size["tunggu_ms"] == 60000 and size["ms_server"] < 10000 and size["bertanya"]
    assert "60.0 detik" in next(r for r in done["log"] if r["tahap"] == "5a")["detail"]["waktu tunggu user"]
    client.post("/api/pilih", 400, pesan=asked["id"], pilihan="hanya")
    assert client.get(f"/api/sesi/isi?id={key}")["statistik"]["persen_bertanya"] == 100


def test_alternatif_bisa_diklik(client):
    client.reply = REPLY | {"metric": "jml_pinjaman_aktif"}
    key = client.session()
    refused = client.ask(key, "berapa pinjaman menunggak per cabang")["pesan"]
    assert "jml_pinjaman_aktif" in refused["jawaban"]["alternatif_id"]
    client.post("/api/pilih", 400, pesan=refused["id"], pilihan="pinjaman_menunggak")
    done = client.post("/api/pilih", pesan=refused["id"], pilihan="jml_pinjaman_aktif")["pesan"]
    assert done["id"] != refused["id"] and done["jawaban"]["metrik"] == "jml_pinjaman_aktif"
    entries = client.get("/api/memory?pengguna=uji-1")["entri"]
    assert [(e["kunci"], e["sumber"]) for e in entries] == [("berapa pinjaman aktif per cabang", "alternatif_diklik")]


def test_jawaban_salah_tidak_muncul_lagi(client):
    key = client.session()
    message = client.ask(key)["pesan"]
    client.post("/api/salah", pesan=message["id"], alasan="angka beda dengan laporan")
    assert client.ask(key)["pesan"]["ukuran"]["sumber"] == "LLM"  # bukan dari memory maupun cache
    assert client.get(f"/api/sesi/isi?id={key}")["pesan"][0]["salah"]["alasan"] == "angka beda dengan laporan"


def test_memory_dan_persetujuan(client):
    key = client.session()
    client.post("/api/memory", pengguna="uji-1", aksi="istilah", istilah="duit nyangkut", metrik="outstanding_pinjaman")
    client.post("/api/memory", 400, pengguna="uji-1", aksi="istilah", istilah="agunan", metrik="outstanding_pinjaman")
    assert client.ask(key, "duit nyangkut per cabang")["pesan"]["jawaban"]["status"] == "ok"
    client.post("/api/memory", pengguna="uji-1", aksi="usulkan", kunci="outstanding per cabang")
    (proposal,) = client.get("/api/usulan")
    client.post("/api/usulan", 400, pengguna="uji-1", id=proposal["id"], setuju=True)
    client.post("/api/usulan", pengguna="squad", id=proposal["id"], setuju=True)
    assert client.ask(client.session("uji-2"))["pesan"]["ukuran"]["sumber"] == "memory global"
    assert client.post("/api/memory", pengguna="uji-1", aksi="hapus_semua")["entri"] == []


@pytest.mark.parametrize("kind", ["md", "jsonl"])
def test_unduh_log(client, kind):
    key = client.session()
    client.ask(key)
    text = client.get(f"/api/unduh?id={key}&format={kind}")
    assert "outstanding per cabang" in text and "outstanding_pinjaman" in text and "Melati" in text


def test_masking_tidak_menyimpan_nilai_asli(client, tmp_path):
    client.settings["log_masking"] = True
    client.reply = PERIOD
    key = client.session()
    asked = client.ask(key, "outstanding dari juli 2026")["pesan"]
    assert client.post("/api/pilih", pesan=asked["id"], pilihan="hanya")["pesan"]["jawaban"]["tabel"]["baris"]
    client.reply = REPLY
    assert client.ask(key)["pesan"]["jawaban"]["tabel"]["baris"]  # user tetap melihat jawabannya
    client.ask(key, "outstanding nasabah Budi Santoso")
    for name in ("chat.db", "audit.db", "memory.db", "cache.db"):
        content = (tmp_path / name).read_bytes().lower()
        assert not any(v in content for v in (b"melati", b"budi", b"santoso", b"2026-07", b"jul 2026")), name
    assert "Melati" not in client.get(f"/api/unduh?id={key}&format=md")


@pytest.mark.parametrize("path, body", [
    ("/api/tanya", {}), ("/api/tanya", {"sesi": "x", "pertanyaan": "os"}), ("/api/tanya", []),
    ("/api/sesi/buat", {"pengguna": "lain"}), ("/api/waktu", {"pesan": 1, "ms": -5}), ("/api/pilih", {"pesan": 99}),
    ("/api/memory", {"pengguna": "uji-1", "aksi": "lain"}),
    ("/api/memory", {"pengguna": "uji-1", "aksi": "hapus", "jenis": "session"})])
def test_permintaan_salah_ditolak(client, path, body):
    assert client.raw("POST", path, body)[0] == 400


def test_pertanyaan_panjang_dan_opsi_asing_ditolak(client):
    key = client.session()
    client.post("/api/tanya", 400, sesi=key, pertanyaan="a" * 301)
    client.post("/api/sesi/ubah", 400, id=key, opsi={"grup": "manajemen"})
    client.post("/api/sesi/ubah", 400, id=key, opsi={"model": "lain"})


def test_permintaan_dari_situs_lain_ditolak(client):
    assert client.raw("GET", "/api/info", headers={"Host": "jahat.example"})[0] == 403
    assert client.raw("POST", "/api/tanya", {"pertanyaan": "os"}, {"Content-Type": "text/plain"})[0] == 415


def test_halaman_dan_info_tanpa_key_dan_rumus(client, monkeypatch):
    monkeypatch.setenv("TOKENKU_API_KEY", "rahasia-uji")
    page, info = client.get("/"), client.get("/api/info")
    assert "Data Mart" in page and len(info["metrik"]) == 8
    assert "rahasia-uji" not in page + json.dumps(info) and "SUM(" not in json.dumps(info)
    assert client.raw("GET", "/../config.yaml")[0] == 404
    assert client.get("/api/uji")["evaluasi"]
