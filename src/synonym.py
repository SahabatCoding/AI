"""Calon sinonim metrik untuk kata yang belum dikenal. LOKAL, tanpa LLM.

Urutan sumber (lihat runner):
  1a. memory istilah yang SUDAH disetujui penyetuju  -> diterapkan sanitizer sebelum allowlist
  1b. daftar `calon_sinonim` di allowlist.yaml       -> opsional, tidak wajib dirawat
  1c. konteks kalimat                                 -> di modul ini

Konteks kalimat: kata asing dianggap sebagai satu kata yang hilang dari frasa nama/sinonim metrik.
"sisa hutang" cocok dengan "sisa pinjaman" bila 'hutang' diisi 'pinjaman'. Kata pendamping ('sisa') harus
khas untuk nama metrik, supaya kata umum seperti 'pinjaman' tidak menyarankan semua metrik.
Lalu SELURUH kalimat setelah kata itu diganti diperiksa ulang oleh filter metrik: metrik itu harus menjadi
satu-satunya pilihan teratas, tanpa metrik draf, istilah di luar kamus, atau metrik lain yang sama kuat.

Hasilnya hanya saran. User memilih (berlaku untuk pertanyaan itu saja), penyetuju yang menjadikannya berlaku.
Definisi dan rumus tetap dari kamus metrik: yang disimpan hanya istilah -> id metrik.
"""
import re
from difflib import SequenceMatcher

from common import StageStop
from lexicon import SIMILAR
from metric_filter import MIN_SCORE

WORD_RE = re.compile(r"[a-z]{3,20}")
TOKEN_RE = re.compile(r"\{[a-z]+_\d+\}|[a-z]+|\d+")


def eligible(word, sanitizer):
    """Boleh dijadikan calon sinonim? Bukan kata resmi, bukan kata yang belum didukung, bukan bulan, dan tidak
    sama atau mirip nilai bisnis atau kode terdaftar (bisa saja nama cabang atau kode yang salah tulis)."""
    if not WORD_RE.fullmatch(word) or word in sanitizer.allowed or word in sanitizer.unsupported \
            or word in sanitizer.months:
        return False
    sensitive = sanitizer.value_words | set(sanitizer.blocked)
    return not any(word == value or (len(value) >= 4 and SequenceMatcher(None, word, value).ratio() >= SIMILAR)
                   for value in sensitive)


def _top(metric_filter, question, group):
    """Id metrik teratas untuk kalimat ini, atau None bila filter menolak atau ragu."""
    try:
        found = metric_filter.filter(question, group)
    except StageStop:
        return None, 0
    if found.unsure or not found.candidates:
        return None, 0
    metric, score = found.candidates[0]
    return metric["id"], score


def _replace(text, word, new):
    return re.sub(rf"(?<![\w{{]){re.escape(word)}(?![\w}}])", new, text)


def suggest(text, word, metric_filter, group, hints, limit=3):
    """[(metrik, sumber)] untuk `word` di kalimat `text` (sudah disanitasi, berplaceholder)."""
    tokens = TOKEN_RE.findall(text)
    positions = [i for i, token in enumerate(tokens) if token == word]
    rest = [token for token in tokens if token != word]
    # Metrik yang sudah disebut utuh tanpa kata ini tidak butuh kata ini: kata itu bukan sinonimnya
    # ("outstanding budi" tidak menjadikan 'budi' sinonim outstanding).
    candidates = [m for m in metric_filter.visible(group) if not metric_filter.named(m, rest)]
    scored = {}
    for metric in candidates:
        for phrase in metric_filter.phrases[metric["id"]]:
            if len(phrase) < 2:
                continue  # frasa satu kata tidak punya konteks
            for position in positions:
                for slot, filler in enumerate(phrase):
                    start = position - slot
                    trial = tokens[:position] + [filler] + tokens[position + 1:]
                    if start < 0 or trial[start:start + len(phrase)] != phrase:
                        continue
                    context = phrase[:slot] + phrase[slot + 1:]
                    if metric_filter.context_weight(context) < MIN_SCORE:
                        continue
                    top, score = _top(metric_filter, " ".join(trial), group)
                    if top == metric["id"]:
                        scored[metric["id"]] = max(scored.get(metric["id"], 0), score)
    result = [(metric_filter.metric(key), "konteks kalimat")
              for key in sorted(scored, key=lambda k: (-scored[k], k))]
    visible = {m["id"] for m in candidates}
    for key in hints.get(word, []):  # 1b: daftar manual, tetap diperiksa terhadap seluruh kalimat
        # Daftar tidak membawa konteks: buang bila kalimat memuat kata khas metrik lain ("hutang aktif").
        if key in visible and key not in scored and not metric_filter.foreign(metric_filter.metric(key), rest):
            official = metric_filter.metric(key)["sinonim"][0].lower()
            if _top(metric_filter, _replace(text, word, official), group)[0] == key:
                result.append((metric_filter.metric(key), "daftar calon_sinonim"))
    return result[:limit]
