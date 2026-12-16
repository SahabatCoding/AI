"""Memeriksa balasan LLM. Balasan LLM dianggap tidak tepercaya sampai lolos semua cek di sini.

Tidak ada perbaikan atau pengulangan otomatis: salah = ditolak.
"""
import json
import re
from datetime import date, timedelta

import jsonschema

from common import StageStop
from metric_filter import NO_DEFINITION
from payload import load_schema


def covers_whole_units(period, grain):
    """Apakah periode terdiri dari bulan/kuartal/tahun utuh? Minggu memang bisa melintasi bulan."""
    if grain == "minggu":
        return True
    months = {"bulan": 1, "kuartal": 3, "tahun": 12}[grain]
    start = date.fromisoformat(period["awal"])
    after = date.fromisoformat(period["akhir"]) + timedelta(days=1)
    return all(d.day == 1 and (d.month - 1) % months == 0 for d in (start, after))


class SpecValidator:
    def __init__(self):
        self.schema = load_schema("query_spec.schema.json")

    def validate(self, raw, found, placeholders, checks=None):
        """Kembalikan spec yang sah. `checks` diisi cek yang sudah lolos, untuk log."""
        checks = checks if checks is not None else []

        def reject(message):
            raise StageStop(f"Balasan AI ditolak: {message} Coba tulis ulang pertanyaannya.", "spec_tidak_valid")

        try:
            spec = json.loads(raw)
        except json.JSONDecodeError:
            reject("bukan JSON yang sah.")
        try:
            jsonschema.validate(spec, self.schema)
        except jsonschema.ValidationError as error:
            reject(f"tidak sesuai skema ({error.message[:150]}).")
        checks.append("JSON Schema")

        if spec["status"] == "unknown":
            raise StageStop(NO_DEFINITION, "belum_ada_definisi", [m["nama"] for m, _ in found.candidates[:3]])

        if spec["status"] == "clarify":
            request = spec.get("clarify") or reject("klarifikasi tanpa pilihan.")
            period = {"{" + n + "}" for n in placeholders if n.startswith("periode_")}
            known = {"metric": {m["id"] for m, _ in found.candidates},
                     "dimension": {d["id"] for d in found.dimensions}, "period": period,
                     "scope": {"{" + n + "}" for n in placeholders} - period}[request["type"]]
            wrong = [option for option in request["options"] if option not in known]
            if wrong:
                reject(f"pilihan klarifikasi {', '.join(wrong)} tidak ada di daftar.")
            checks.append("pilihan klarifikasi ada di daftar")
            return spec
        if "clarify" in spec:
            reject("klarifikasi diisi padahal statusnya bukan clarify.")

        metric = next((m for m, _ in found.candidates if m["id"] == spec["metric"]), None)
        if metric is None:
            reject(f"metrik '{spec['metric']}' tidak ada di daftar yang dikirim.")
        checks.append("metrik ada di daftar")

        dims = set(metric["dimensi_berlaku"])
        wrong = [d for d in spec["group_by"] if d not in dims]
        wrong += [f["dim"] for f in spec["filters"] if f["dim"] not in dims | {"periode"}]
        if wrong:
            reject(f"dimensi {', '.join(wrong)} tidak berlaku untuk metrik ini.")
        if spec["time_grain"] and spec["time_grain"] not in metric["grain_waktu"]:
            reject(f"rincian per {spec['time_grain']} tidak berlaku untuk metrik ini.")
        checks.append("dimensi dan rincian waktu berlaku")

        used = []
        for item in spec["filters"]:
            for value in item["values"]:
                name = value.strip("{}")
                if name not in placeholders:
                    reject(f"placeholder {value} tidak ada di pertanyaan.")
                if re.sub(r"_\d+$", "", name) != item["dim"]:
                    reject(f"placeholder {value} dipakai untuk dimensi {item['dim']}.")
                used.append(name)
        if len(used) != len(set(used)) or len({f["dim"] for f in spec["filters"]}) != len(spec["filters"]):
            reject("filter ganda.")
        missing = sorted(set(placeholders) - set(used))
        if missing:  # tanpa cek ini, filter yang terlewat akan menghasilkan angka salah tanpa peringatan
            reject(f"syarat {', '.join(missing)} dari pertanyaan terlewat.")
        checks.append("semua placeholder dipakai dengan benar")

        if sum(name.startswith("periode_") for name in used) > 1 and not spec["time_grain"]:
            reject("beberapa periode diminta tanpa rincian waktu.")
        if spec["time_grain"]:
            for name in used:
                if name.startswith("periode_") and not covers_whole_units(placeholders[name], spec["time_grain"]):
                    reject(f"rincian per {spec['time_grain']} lebih besar dari periode yang diminta.")
        checks.append("rincian waktu sesuai periode")
        return spec
