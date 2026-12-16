"""Bertanya balik saat pertanyaan ambigu.

Pilihan selalu dari daftar tertutup dan teksnya dari templat di sini, bukan dari LLM.
Pilihan user diterapkan dengan menulis ulang pertanyaan berplaceholder, lalu alur jalan seperti biasa,
jadi semua pengecekan (draf, hak akses, validasi) tetap berlaku.
"""
import re
from dataclasses import dataclass, field

from common import StageStop

MONTHS = "Jan Feb Mar Apr Mei Jun Jul Agu Sep Okt Nov Des".split()
TEXT = {
    "periode": "Periode yang kamu maksud yang mana?",
    "metrik": "Metrik yang kamu maksud yang mana?",
    "definisi": "Metrik ini dihitung pada satu tanggal, bukan dirata-rata sepanjang periode. "
                "Mau ditampilkan bagaimana?",
    "rentang": "Mau dilihat untuk rentang waktu berapa lama?",
    "dimensi": "Mau dirinci menurut apa?",
    "nilai": "Bagian mana yang kamu maksud?",
}
RANGES = {"minggu": (1, 3), "bulan": (3, 6, 12), "kuartal": (6, 12, 24)}  # bulan terakhir yang ditawarkan
LLM_KINDS = {"metric": "metrik", "dimension": "dimensi", "period": "nilai", "scope": "nilai"}
GRAIN_RE = re.compile(r"\b(tren|perkembangan|mingguan|bulanan|kuartalan|tahunan"
                      r"|(per|tiap|setiap) (minggu|bulan|kuartal|tahun))\b")
WHOLE_PERIOD_RE = re.compile(r"\b(sepanjang|selama)\b ?")


@dataclass
class Ask:
    kind: str
    trigger: str
    options: list = field(default_factory=list)  # [(id, label)]

    def public(self):
        return {"jenis": self.kind, "opsi": [{"id": key, "label": label} for key, label in self.options]}


def show_date(day):
    """'2026-03-31' -> '31 Mar 2026'."""
    year, month, number = str(day).split("-")
    return f"{int(number)} {MONTHS[int(month) - 1]} {year}"


def show_span(period):
    return f"{show_date(period['awal'])} - {show_date(period['akhir'])}"


def detect(clean, found, today):
    """Keraguan yang bisa dikenali tanpa LLM. None = tidak ada."""
    if found.unsure:
        return Ask("metrik", found.unsure_reason, [(m["id"], m["nama"]) for m in found.unsure])
    if clean.open_periods:
        period = clean.placeholders[clean.open_periods[0]]
        return Ask("periode", "periode 'dari ...' tanpa akhir", [
            ("hanya", f"Hanya {show_span(period)}"),
            ("sampai_acuan", f"{show_date(period['awal'])} sampai {show_date(today)}")])
    top = found.candidates[0][0] if found.candidates else {}
    if top.get("tanya_sepanjang_periode") and WHOLE_PERIOD_RE.search(clean.question) \
            and not GRAIN_RE.search(clean.question):
        return Ask("definisi", "kata 'selama/sepanjang' pada metrik posisi", [
            ("akhir", "Posisi di akhir periode saja"), ("rinci", f"Posisi akhir tiap {_detail_unit(clean)}")])
    unit = trend_unit(clean.question)
    if unit in RANGES and not any(name.startswith("periode_") for name in clean.placeholders):
        return Ask("rentang", "tren tanpa rentang waktu", [
            (str(n), f"{n} bulan terakhir ({show_span(last_months(n, today))})") for n in RANGES[unit]])
    return None


def trend_unit(question):
    """Satuan rincian waktu yang diminta. 'tren' tanpa satuan berarti bulan."""
    match = GRAIN_RE.search(question)
    if not match:
        return None
    units = re.findall(r"\b(?:per|tiap|setiap) (minggu|bulan|kuartal|tahun)\b|\b(minggu|bulan|kuartal|tahun)an\b", question)
    return next((a or b for a, b in units), "bulan")


def last_months(count, today):
    index = today.year * 12 + today.month - count
    return {"awal": f"{index // 12}-{index % 12 + 1:02d}-01", "akhir": today.isoformat()}


def from_llm(reply, found, placeholders):
    """Ubah permintaan klarifikasi LLM (sudah lolos validator) menjadi pilihan dengan label dari kode."""
    names = {m["id"]: m["nama"] for m, _ in found.candidates} | {d["id"]: d["nama"] for d in found.dimensions}

    def label(option):
        value = placeholders.get(option.strip("{}"))
        if value is None:
            return names[option]
        return show_span(value) if isinstance(value, dict) else value

    return Ask(LLM_KINDS[reply["type"]], f"diminta LLM ({reply['type']})",
               [(option, label(option)) for option in reply["options"]])


def _detail_unit(clean):
    periods = [p for name, p in clean.placeholders.items() if name.startswith("periode_")]
    return "minggu" if periods and all(p["awal"][:7] == p["akhir"][:7] for p in periods) else "bulan"


def apply(choice, clean, metric_filter, today):
    """Terapkan {"jenis", "pilihan"} pada hasil sanitizer. Pilihan tak dikenal ditolak."""
    kind, option = choice["jenis"], choice["pilihan"]
    if kind == "periode" and option in ("hanya", "sampai_acuan"):
        if option == "sampai_acuan":
            for name in clean.open_periods:
                clean.placeholders[name] = clean.placeholders[name] | {"akhir": str(today)}
        clean.open_periods = []
    elif kind == "metrik" and option in metric_filter.phrases:
        clean.question = metric_filter.rewrite(clean.question, option)
    elif kind == "definisi" and option in ("akhir", "rinci"):
        clean.question = WHOLE_PERIOD_RE.sub("", clean.question).strip()
        if option == "rinci":
            clean.question = f"{clean.question.rstrip('?. ')} per {_detail_unit(clean)}"
    elif kind == "rentang" and option in {str(n) for values in RANGES.values() for n in values}:
        clean.placeholders["periode_1"] = {"teks": f"{option} bulan terakhir"} | last_months(int(option), today)
        clean.question = f"{clean.question.rstrip('?. ')} {{periode_1}}"
    elif kind == "dimensi" and option in {d["id"] for d in metric_filter.dimensions}:
        clean.question = f"{clean.question.rstrip('?. ')} per {option}"
    elif kind == "nilai" and option.strip("{}") in clean.placeholders:
        _keep_only(option.strip("{}"), clean)
    else:
        raise StageStop("Pilihan tidak dikenal. Tulis ulang pertanyaannya.", "tidak_bisa_menjawab")


def _keep_only(chosen, clean):
    """Buang nilai lain yang sejenis (periode lain, atau cabang/wilayah/produk lain)."""
    is_period = chosen.startswith("periode_")
    for name in [n for n in clean.placeholders if n != chosen and n.startswith("periode_") == is_period]:
        dimension = name.rsplit("_", 1)[0]
        # "cabang {1} dan {2}" -> "cabang {2}"; selain itu buang beserta kata di depannya.
        text, count = re.subn(rf"\{{{name}\}} (?:dan|atau) (?=\{{)", "", clean.question)
        clean.question = text if count else re.sub(
            rf"(?:\b(?:dan|atau|di|pada|{dimension}) )*\{{{name}\}} ?", "", clean.question)
        del clean.placeholders[name]
    clean.open_periods = [n for n in clean.open_periods if n in clean.placeholders]
    clean.question = clean.question.strip()
