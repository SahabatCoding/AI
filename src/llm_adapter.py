"""Satu-satunya tempat yang berbicara dengan penyedia LLM.

Memakai klien resmi `openai` untuk endpoint kompatibel OpenAI. Ganti penyedia/model di config.yaml.
Seluruh isi yang dikirim adalah `payload_json`, tanpa prompt tersembunyi.
"""
import os
import queue
import threading
import time
from functools import lru_cache

import openai


CALL_FACTS = ("token masuk", "token keluar", "alasan berhenti", "balasan mentah")


class LLMError(Exception):
    """Kegagalan teknis pemanggilan LLM, pesannya aman ditampilkan ke user."""


@lru_cache
def _client(key, base_url, timeout):
    """Klien dipakai ulang supaya tidak membuka koneksi baru tiap pertanyaan."""
    return openai.OpenAI(api_key=key, base_url=base_url, timeout=timeout, max_retries=0)


def billed(detail):
    """(token masuk, token keluar) semua panggilan di log tahap 5, termasuk cadangan yang tidak terpakai."""
    calls = detail.get("panggilan") or [detail]
    return tuple(sum(call.get(key) or 0 for call in calls) for key in ("token masuk", "token keluar"))


def call_llm(payload_json, config, meta=None):
    """Kirim payload, kembalikan teks balasan apa adanya. `meta` diisi data untuk log.

    Batas waktu total dijaga di sini, karena timeout klien HTTP hanya menghitung jeda antar data:
    server yang mengirim sedikit demi sedikit bisa melewatinya.

    Bila `cadangan_detik` diisi dan panggilan pertama belum dijawab, panggilan kedua dikirim dan
    yang lebih dulu berhasil dipakai. Ini soal kecepatan, bukan mengulang jawaban yang salah.

    Tiap panggilan menjadi satu baris di `meta["panggilan"]`. Panggilan yang kalah cepat belum diketahui
    tokennya, jadi diisi perkiraan; angka aslinya dikirim ke `config["susulan"]` bila balasannya tiba.
    """
    meta = meta if meta is not None else {}
    meta.update({"penyedia": config["penyedia"], "model": config["model"]})
    finished, lock, calls, results = queue.Queue(), threading.Lock(), [], {}
    limit = min(config["timeout_detik"], config.get("sisa_detik", config["timeout_detik"]))
    deadline, closed = time.monotonic() + limit, False

    def work(number):
        own, start, raw, problem = {}, time.perf_counter(), None, None
        try:
            raw = _request(payload_json, config, own)
        except Exception as error:  # diteruskan ke pemanggil di bawah
            problem = error
        facts = {"waktu ms": round((time.perf_counter() - start) * 1000),
                 **{key: own[key] for key in CALL_FACTS if key in own}}
        with lock:
            results[number] = facts | ({"gagal": str(problem)} if problem else {})
            late = closed
        finished.put((number, raw, own, problem))
        if late and config.get("susulan"):
            config["susulan"](number, results[number])

    def start(reason):
        calls.append({"urutan": len(calls) + 1, "alasan": reason})
        threading.Thread(target=work, args=(len(calls) - 1,), daemon=True).start()

    def wait(until):
        return finished.get(timeout=max(0, until - time.monotonic()))

    def close(winner=None):
        nonlocal closed
        with lock:
            closed = True
            for number, call in enumerate(calls):
                call.update(results.get(number, {}))
                if number == winner:
                    call["hasil"] = "dipakai"
                elif "gagal" in call:
                    call["hasil"] = "gagal"
                else:
                    call["hasil"] = "selesai, tidak dipakai" if number in results else "belum selesai, tidak dipakai"
                    if number not in results and winner is not None:
                        call.update({key: own[key] for key in ("token masuk", "token keluar") if key in own})
                        call["token"] = "perkiraan, disamakan dengan panggilan yang dipakai"
        meta.update({"jumlah panggilan": len(calls), "panggilan": calls})

    start("pertama")
    try:
        hedge = config["cadangan_detik"]
        try:
            number, raw, own, error = wait(min(deadline, time.monotonic() + hedge) if hedge else deadline)
        except queue.Empty:
            if not hedge:
                raise
            start(f"cadangan: belum ada jawaban setelah {hedge} detik")
            number, raw, own, error = wait(deadline)
            if error:
                number, raw, own, error = wait(deadline)
    except queue.Empty:
        close()
        raise LLMError(f"LLM tidak menjawab dalam {limit:.1f} detik.") from None
    meta.update(own)
    close(None if error else number)
    if error:
        raise error
    return raw


def _request(payload_json, config, meta):
    meta.update({"penyedia": config["penyedia"], "model": config["model"],
                 "reasoning_effort": config["reasoning_effort"] or "mati"})
    key = os.environ.get(config["api_key_env"])
    if not key:
        raise LLMError(f"Environment variable {config['api_key_env']} belum diisi. "
                       "Isi dulu, lalu buka ulang terminal.")
    base_url = os.environ.get(config["base_url_env"])
    if not base_url:
        raise LLMError(f"Environment variable {config['base_url_env']} belum diisi. "
                       "Isi dulu, lalu buka ulang terminal.")
    options = {}
    if config["response_format"]:
        options["response_format"] = {"type": config["response_format"]}
    if config["reasoning_effort"]:
        options["reasoning_effort"] = config["reasoning_effort"]
    if config["temperature"] is not None:
        options["temperature"] = config["temperature"]
    client = _client(key, base_url, config["timeout_detik"])
    try:
        response = client.chat.completions.create(
            model=config["model"], max_tokens=config["max_tokens"],
            messages=[{"role": "user", "content": payload_json}], **options)
    except openai.APITimeoutError as error:
        raise LLMError(f"LLM tidak menjawab dalam {config['timeout_detik']} detik.") from error
    except openai.AuthenticationError as error:
        raise LLMError("API key ditolak penyedia.") from error
    except openai.RateLimitError as error:
        raise LLMError("Kuota atau batas pemakaian LLM tercapai.") from error
    except openai.APIStatusError as error:
        raise LLMError(f"Penyedia LLM membalas HTTP {error.status_code}.") from error
    except openai.APIConnectionError as error:
        raise LLMError("Tidak bisa terhubung ke penyedia LLM.") from error

    if response.usage:
        meta.update({"token masuk": response.usage.prompt_tokens,
                     "token keluar": response.usage.completion_tokens})
    if not response.choices:
        raise LLMError("Balasan LLM kosong.")
    choice = response.choices[0]
    meta["alasan berhenti"] = choice.finish_reason
    meta["balasan mentah"] = choice.message.content or ""
    if choice.finish_reason == "length":
        raise LLMError("Balasan LLM terpotong, naikkan max_tokens di config.yaml.")
    return meta["balasan mentah"]
