"""v3: calon sinonim metrik dari konteks kalimat (lokal), konfirmasi user, dan persetujuan penyetuju.

Data dummy (data/seed.py) dan LLM PALSU yang hanya memakai id metrik dari payload. Tidak ada panggilan keluar.
"""
import json
import sqlite3

import pytest

import common
import synonym
from memory import Memory
from runner import Runner
from test_web import client  # noqa: F401  (fixture server web dengan LLM palsu)
from trace import Trace

USERS = {"manajemen": "uji-1", "keuangan": "uji-3", "operasional": "uji-4", "risiko": "uji-5"}


class World:
    def __init__(self, db_path, tmp_path):
        self.config = common.load_config()
        self.config["database"]["path"] = str(db_path)
        self.config["cache"].update(pola_aktif=False, jawaban_detik=0)
        self.config["memory"]["path"] = str(tmp_path / "memory.db")
        self.config["istilah_baru"]["aktif"] = False  # tidak bergantung pada nilai di config.yaml lokal
        self.memory = Memory(self.config["memory"], common.load_registry())
        self.path, self.sent = tmp_path, []

    def llm(self, payload, cfg, meta=None):
        """Patuh payload: memilih metrik pertama yang DIKIRIM, filter dari placeholder yang dikirim."""
        data = json.loads(payload)
        self.sent.append(data)
        filters = {}
        for name in data["placeholders"]:
            filters.setdefault(name.strip("{}").rsplit("_", 1)[0], []).append(name)
        return json.dumps({"status": "ok", "metric": data["metrics"][0]["id"], "group_by": ["cabang"],
                           "time_grain": None,
                           "filters": [{"dim": d, "op": "in", "values": v} for d, v in filters.items()]})

    def runner(self):
        return Runner(self.config, llm=self.llm, memory=self.memory)

    def ask(self, question, group="manajemen", choice=None):
        self.trace = Trace("silent", audit_path=self.path / "audit.db")
        return self.runner().run(question, self.trace, group, USERS[group], choice)

    def pick(self, question, metric_id, group="manajemen"):
        label = self.runner().filter.metric(metric_id)["nama"]
        return self.ask(question, group, {"jenis": "metrik", "pilihan": metric_id, "label": label,
                                          "sumber": "alternatif_diklik"})

    def approve(self, term, metric_id):
        sanitizer = self.runner().sanitizer
        self.memory.approve_synonym(term, metric_id, "squad", "pinjaman", lambda w: synonym.eligible(w, sanitizer))


@pytest.fixture
def world(db_path, tmp_path):
    return World(db_path, tmp_path)


# --- konteks kalimat --------------------------------------------------------------------------

@pytest.mark.parametrize("question, expected", [
    ("sisa hutang per cabang", ["outstanding_pinjaman"]),          # sisa pinjaman
    ("saldo hutang per cabang", ["outstanding_pinjaman"]),         # saldo pinjaman
    ("hutang aktif per cabang", ["jml_pinjaman_aktif"]),           # pinjaman aktif, bukan outstanding
    ("jumlah tagihan aktif per cabang", ["jml_pinjaman_aktif"]),   # kata tanpa daftar calon_sinonim
    ("saldo tagihan per cabang", ["outstanding_pinjaman"]),
])
def test_saran_dari_konteks_kalimat(world, question, expected):
    answer = world.ask(question)
    assert answer["status"] == "ditolak" and answer["alternatif_id"] == expected and not world.sent
    stage2 = next(r for r in world.trace.records if r["tahap"] == 2)
    assert list(stage2["detail"]["calon sinonim (lokal, menunggu pilihan user)"].values()) == [expected]


def test_kata_sama_konteks_berbeda_metrik_berbeda(world):
    both = world.ask("rata-rata hutang per cabang")["alternatif_id"]
    assert set(both) == {"rata_outstanding", "rata_hari_tunggakan"}  # dua arti sama kuat: user memilih
    assert world.ask("sisa hutang per cabang")["alternatif_id"] == ["outstanding_pinjaman"]


@pytest.mark.parametrize("question", [
    "xyzzy pinjaman per cabang",      # 'pinjaman' dipakai banyak metrik: konteks tidak khas
    "outstanding budi per cabang",    # metrik sudah disebut utuh: 'budi' bukan sinonimnya
    "hutang macet per cabang",        # satu-satunya frasa cocok milik metrik draf
    "tagihan per cabang",             # tanpa kata pendamping dan tanpa daftar calon
    "sisa hutang selain melati",      # ada kata yang belum didukung
    "sisa hutang budi per cabang",    # dua kata asing: tidak ditebak
])
def test_tanpa_saran(world, question):
    answer = world.ask(question)
    assert answer["status"] == "ditolak" and answer["alternatif"] == [] and not world.sent


def test_saran_hanya_metrik_dalam_hak_grup(world):
    assert world.ask("rata-rata hutang per cabang", "keuangan")["alternatif_id"] == ["rata_outstanding"]
    assert world.ask("rata-rata hutang per cabang", "risiko")["alternatif_id"] == ["rata_hari_tunggakan"]
    assert world.ask("rata-rata hutang per cabang", "operasional")["alternatif_id"] == []


def test_daftar_calon_sinonim_tetap_diperiksa_seluruh_kalimat(world):
    assert world.ask("hutang per cabang")["alternatif_id"] == ["outstanding_pinjaman"]   # 1b
    assert world.ask("berapa telat per cabang")["alternatif_id"] == ["rata_hari_tunggakan"]
    # 'gadaian' ada di daftar, tetapi mirip 'gadai' dari nama produk (master data): tidak disarankan.
    assert world.ask("berapa gadaian per cabang")["alternatif_id"] == []


def test_sinonim_lokal_bisa_dimatikan(world):
    world.config["sinonim_lokal"]["aktif"] = False
    assert world.ask("saldo tagihan per cabang")["alternatif"] == []
    assert world.ask("sisa hutang per cabang")["alternatif_id"] == ["outstanding_pinjaman"]  # daftar lama tetap


@pytest.mark.parametrize("word, ok", [
    ("hutang", True), ("tagihan", True), ("kenangan", False), ("melatih", False), ("maret", False),
    ("tertinggi", False), ("outstanding", False), ("c01", False), ("ab", False), ("x7k", False)])
def test_kata_yang_boleh_jadi_calon(world, word, ok):
    assert synonym.eligible(word, world.runner().sanitizer) is ok


def test_lebih_dulu_dari_llm(world):
    world.config["istilah_baru"]["aktif"] = True
    assert world.ask("sisa hutang per cabang")["alternatif_id"] == ["outstanding_pinjaman"] and not world.sent


# --- konfirmasi user: hanya untuk pertanyaan itu -----------------------------------------------

def test_pilihan_user_hanya_berlaku_sekali(world):
    question = "sisa hutang per cabang maret 2026"
    answer = world.pick(question, "outstanding_pinjaman")
    assert answer["status"] == "ok" and answer["metrik"] == "outstanding_pinjaman"
    assert "hutang" not in world.sent[-1]["question"] and "outstanding" in world.sent[-1]["question"]
    assert answer["sinonim_dipilih"] == [{"kata": "hutang", "metrik": "Outstanding Pinjaman"}]
    assert answer["kunci"]["sinonim"] == [["hutang", "outstanding_pinjaman"]]
    assert world.memory.synonyms() == [{"istilah": "hutang", "metrik": "outstanding_pinjaman", "dipilih": 1,
                                        "pengguna": 1}]
    again = world.ask(question)
    assert again["status"] == "ditolak" and again["alternatif_id"] == ["outstanding_pinjaman"]
    assert world.memory.lexicon_listing() == [] and world.memory.lexicon("uji-1", "manajemen", "pinjaman", 180) == {}


@pytest.mark.parametrize("group, metric_id", [
    ("manajemen", "jml_barang_jaminan"),    # bukan saran untuk kalimat ini
    ("operasional", "rata_outstanding"),    # di luar hak grup
    ("manajemen", "pinjaman_menunggak"),    # draf
])
def test_pilihan_palsu_ditolak_server(world, group, metric_id):
    answer = world.pick("sisa hutang per cabang", metric_id, group)
    assert answer["status"] != "ok" and world.memory.synonyms() == [] and not world.sent


# --- persetujuan penyetuju: baru dipakai ulang ---------------------------------------------------

def test_setelah_disetujui_dipakai_ulang_tanpa_saran(world):
    world.pick("sisa hutang per cabang", "outstanding_pinjaman")
    world.approve("hutang", "outstanding_pinjaman")
    answer = world.ask("sisa hutang per cabang maret 2026", "keuangan")  # grup lain dengan hak yang sama
    assert answer["status"] == "ok" and answer["metrik"] == "outstanding_pinjaman"
    assert answer["istilah"] == [{"kata": "hutang", "arti": "outstanding", "status": "terkonfirmasi"}]
    assert "hutang" not in json.dumps(world.sent[-1])
    entry = world.memory.lexicon_listing()[0]
    assert (entry["jenis"], entry["lingkup"], entry["metrik"], entry["oleh"]) == \
        ("sinonim", "bisnis", "outstanding_pinjaman", "squad")


def test_disetujui_tetap_ikut_hak_akses(world):
    world.approve("hutang", "outstanding_pinjaman")
    assert world.memory.lexicon("uji-5", "risiko", "pinjaman", 180) == {}   # risiko tidak berhak outstanding
    answer = world.ask("sisa hutang per cabang", "risiko")
    assert answer["status"] == "ditolak" and "Outstanding" not in json.dumps(answer["alternatif"])


@pytest.mark.parametrize("term, metric_id", [
    ("outstanding", "outstanding_pinjaman"),   # sudah resmi
    ("kenangan", "outstanding_pinjaman"),      # mirip nilai cabang
    ("tertinggi", "outstanding_pinjaman"),     # belum didukung
    ("hutang", "pinjaman_menunggak"),          # metrik draf
    ("hutang", "tidak_ada"),
])
def test_persetujuan_yang_tidak_sah_ditolak(world, term, metric_id):
    with pytest.raises(ValueError):
        world.approve(term, metric_id)
    assert world.memory.lexicon_listing() == []


def test_satu_istilah_satu_metrik(world):
    world.approve("hutang", "outstanding_pinjaman")
    with pytest.raises(ValueError):
        world.approve("hutang", "jml_pinjaman_aktif")


@pytest.mark.parametrize("change", [{"versi": 99}, {"status": "draf"}, {"grup_akses": ["risiko"]}])
def test_metrik_berubah_sinonim_tidak_dipakai(world, change):
    world.approve("hutang", "outstanding_pinjaman")
    world.memory.metrics["outstanding_pinjaman"] = world.memory.metrics["outstanding_pinjaman"] | change
    assert world.memory.lexicon("uji-1", "manajemen", "pinjaman", 180) == {}


def test_nonaktif_suara_salah_dan_hapus(world):
    world.approve("hutang", "outstanding_pinjaman")
    entry = world.memory.lexicon_listing()[0]["id"]
    world.memory.vote("uji-2", ["hutang"], "salah", "manajemen", "pinjaman")
    assert world.memory.lexicon("uji-2", "manajemen", "pinjaman", 180) == {}
    assert world.memory.lexicon("uji-1", "manajemen", "pinjaman", 180) == {"hutang": "outstanding"}
    with pytest.raises(ValueError):
        world.memory.correct_term(entry, "pinjaman", "squad", world.runner().sanitizer.allowed)
    world.memory.decide_term(entry, "nonaktifkan", "squad")
    assert world.memory.lexicon("uji-1", "manajemen", "pinjaman", 180) == {}
    assert world.ask("sisa hutang per cabang")["status"] == "ditolak"
    world.memory.delete_term(entry)
    assert world.memory.lexicon_listing() == []


def test_tolak_calon_menghapus_bukti(world):
    world.pick("sisa hutang per cabang", "outstanding_pinjaman")
    world.memory.reject_synonym("hutang", "outstanding_pinjaman")
    assert world.memory.synonyms() == []


def test_memory_lama_dimigrasi(tmp_path):
    path = tmp_path / "lama.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE memory_istilah (id INTEGER PRIMARY KEY, istilah TEXT, arti TEXT, jenis TEXT,"
                " lingkup TEXT, datamart TEXT, grup TEXT, status TEXT, pengusul TEXT, dibuat REAL, terakhir REAL,"
                " dipakai INTEGER DEFAULT 0, versi_kamus TEXT, diputuskan REAL, oleh TEXT,"
                " UNIQUE (istilah, lingkup, datamart, grup))")
    con.commit()
    con.close()
    config = common.load_config()["memory"] | {"path": str(path)}
    Memory(config, common.load_registry())
    con = sqlite3.connect(path)
    columns = {r[1] for r in con.execute("PRAGMA table_info(memory_istilah)")}
    con.close()
    assert {"metrik", "versi"} <= columns


# --- web ---------------------------------------------------------------------------------------

def test_web_alur_saran_pilih_setujui(client):  # noqa: F811
    client.reply = {"status": "ok", "metric": "outstanding_pinjaman", "group_by": ["cabang"], "filters": [],
                    "time_grain": None}
    key = client.session()
    refused = client.ask(key, "sisa hutang per cabang")["pesan"]
    assert refused["jawaban"]["alternatif_id"] == ["outstanding_pinjaman"]
    done = client.post("/api/pilih", pesan=refused["id"], pilihan="outstanding_pinjaman")["pesan"]
    assert done["jawaban"]["status"] == "ok"

    client.post("/api/istilah", expect=400, pengguna="uji-1", aksi="setujui_sinonim", istilah="hutang",
                metrik="outstanding_pinjaman")
    listing = client.get("/api/istilah?pengguna=squad")["calon_sinonim"]
    assert listing == [{"istilah": "hutang", "metrik": "outstanding_pinjaman", "dipilih": 1, "pengguna": 1,
                        "status": "calon"}]
    client.post("/api/salah", pesan=done["id"], alasan="maksud saya bukan ini")
    assert client.get("/api/istilah?pengguna=squad")["calon_sinonim"] == []  # klik tidak lagi jadi bukti

    approved = client.post("/api/istilah", pengguna="squad", aksi="setujui_sinonim", istilah="hutang",
                           metrik="outstanding_pinjaman")
    assert approved["istilah"][0]["status"] == "terkonfirmasi"
    again = client.ask(client.session("uji-2"), "sisa hutang per cabang")["pesan"]["jawaban"]
    assert again["status"] == "ok" and again["istilah"][0]["kata"] == "hutang"
