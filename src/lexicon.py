"""Istilah umum yang belum dikenal sistem: kebijakan kirim ke LLM, penerapan pemetaan, dan validasinya.

Tiga lapis yang dipisahkan:
1. `TermPolicy.review`  : boleh tidaknya istilah baru dikirim ke LLM (BUKTI POSITIF, bukan "tidak terdeteksi").
2. `apply_lexicon`      : penerapan pemetaan dari memory, sebelum pengecekan allowlist.
3. `check_mappings`     : validasi pemetaan yang dibalas LLM, sebelum dipakai atau disimpan.

Tidak ada isi kamus bisnis yang keluar dari modul ini ke LLM.
"""
import re
from difflib import SequenceMatcher
from functools import lru_cache

from common import ROOT, words

TERM_RE = re.compile(r"[a-z]{2,20}")
SIMILAR = 0.8   # sama dengan batas typo sanitizer
MAX_PHRASE = 3  # istilah paling banyak 3 kata ("group by", "year to date")
KINDS = ("kata", "instruksi")
HELD_STOP = ("Ada istilah yang belum bisa dipastikan aman untuk diproses. Tulis ulang pertanyaan memakai "
             "istilah metrik, cabang, wilayah, produk, dan periode.")
UNCLEAR_STOP = "Istilah '{term}' belum bisa dipahami. Tulis ulang dengan istilah lain."


@lru_cache(maxsize=4)
def _read_vocabulary(path, mtime):
    lines = (ROOT / path).read_text(encoding="utf-8").splitlines()
    return frozenset(w.strip() for w in lines if w.strip() and not w.startswith("#"))


def load_common_vocabulary(path):
    full = ROOT / path
    return _read_vocabulary(path, full.stat().st_mtime) if full.exists() else frozenset()


def apply_lexicon(text, lexicon):
    """Ganti istilah dari memory dengan arti bakunya, frasa terpanjang lebih dulu. -> (teks, {istilah: arti})."""
    used = {}
    for term in sorted(lexicon, key=lambda t: (-len(t.split()), t)):
        text, count = re.subn(rf"(?<![\w{{]){re.escape(term)}(?![\w}}])", lexicon[term], text)
        if count:
            used[term] = lexicon[term]
    return text, used


def unknown_phrases(text, allowed):
    """Kata di luar allowlist, yang bersebelahan digabung jadi satu frasa (maks 3 kata)."""
    phrases, current = [], []
    for token in re.findall(r"\{[a-z]+_\d+\}|[a-z]+|\d+", text):
        if token in allowed or token.startswith("{"):  # placeholder sudah aman, menjadi pemisah frasa
            if current:
                phrases.append(current)
            current = []
            continue
        current.append(token)
        if len(current) == MAX_PHRASE:
            phrases.append(current)
            current = []
    if current:
        phrases.append(current)
    return [" ".join(p) for p in dict.fromkeys(map(tuple, phrases))]


class TermPolicy:
    """Kebijakan istilah baru. `enabled` dari config, default False."""

    def __init__(self, settings, stale=False):
        settings = settings or {}
        # Hanya boolean true. Teks seperti "aktif", "true", atau "false", angka 1, dsb. = MATI (fail-closed).
        self.invalid = "aktif" in settings and not isinstance(settings["aktif"], bool)
        self.enabled = settings.get("aktif") is True and not stale   # kamus usang = tidak melonggarkan
        self.stale = stale
        self.max_words = settings.get("maks_kata", 3)
        self.ratio = settings.get("rasio_maks", 0.4)
        self.vocabulary = load_common_vocabulary(settings["kosakata_umum"]) if self.enabled else frozenset()

    def review(self, phrases, total_words, sanitizer):
        """True bila SEMUA frasa boleh dikirim ke LLM. Satu kata gagal = seluruh pertanyaan ditahan."""
        if not self.enabled or not phrases:
            return False
        tokens = [w for phrase in phrases for w in phrase.split()]
        if len(tokens) > self.max_words or len(tokens) > self.ratio * max(total_words, 1):
            return False
        return all(self._word_ok(word, sanitizer) for word in tokens)

    def _word_ok(self, word, sanitizer):
        if not TERM_RE.fullmatch(word) or word in sanitizer.unsupported:
            return False
        if word not in self.vocabulary:  # bukti positif: harus ada di kosakata umum
            return False
        # Kosakata umum TIDAK otomatis aman: tolak kata yang mirip nilai bisnis atau kode terdaftar.
        sensitive = sanitizer.value_words | set(sanitizer.blocked)
        return not any(len(value) >= 4 and SequenceMatcher(None, word, value).ratio() >= SIMILAR
                       or word == value for value in sensitive)


def usable_entries(entries, sanitizer):
    """Pemetaan dari memory yang masih relevan dengan kamus sekarang. Yang tidak relevan dilewati."""
    result = {}
    for term, meaning in entries.items():
        term_words, meaning_words = words(term), words(meaning)
        if not term_words or set(term_words) & (sanitizer.value_words | set(sanitizer.blocked)):
            continue  # istilah kini bentrok dengan nilai bisnis
        if set(term_words) <= sanitizer.allowed:
            continue  # istilah sudah resmi dikenal; pemetaan lama tidak perlu dan bisa menyesatkan
        if not meaning_words or not set(meaning_words) <= sanitizer.allowed:
            continue  # arti tidak lagi lolos allowlist
        result[term] = meaning
    return result


def check_mappings(spec, sent_terms, sanitizer, instructions, allowed_meanings):
    """Validasi `istilah` dari balasan LLM. -> {kata: (arti, jenis)} atau ValueError dengan alasannya.

    `allowed_meanings` HARUS sama dengan `allowed_words` yang dikirim di payload: validator tidak boleh
    menerima arti yang dilarang oleh prompt (mis. nama metrik). Sinonim metrik bisnis ditangani lokal
    (src/synonym.py), bukan oleh LLM.
    """
    items = spec.get("istilah") or []
    mapped = {}
    for item in items:
        term, meaning, kind = item["kata"], item["arti"].strip(), item["jenis"]
        if term not in sent_terms:
            raise ValueError(f"istilah '{term}' tidak dikirim.")
        if term in mapped:
            raise ValueError("istilah ganda.")
        if not meaning:
            mapped[term] = ("", kind)
            continue
        meaning_words = words(meaning)
        if meaning != " ".join(meaning_words) or len(meaning_words) > MAX_PHRASE:
            raise ValueError(f"arti '{meaning}' tidak sah.")
        if set(meaning_words) & sanitizer.unsupported:
            raise ValueError(f"arti '{meaning}' memuat istilah yang belum didukung.")
        if not set(meaning_words) <= allowed_meanings:
            raise ValueError(f"arti '{meaning}' memuat kata di luar allowed_words.")
        if set(meaning_words) & (sanitizer.value_words | set(sanitizer.blocked)):
            raise ValueError("arti memuat nilai bisnis.")
        if kind == "instruksi" and meaning not in instructions:
            raise ValueError(f"instruksi '{meaning}' tidak dikenal.")
        mapped[term] = (meaning, kind)
    missing = [t for t in sent_terms if t not in mapped]
    if missing:
        raise ValueError(f"istilah {', '.join(missing)} tidak dipetakan.")
    return mapped
