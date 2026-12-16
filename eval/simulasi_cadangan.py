"""Menghitung efek batas `cadangan_detik` dari waktu panggilan tunggal yang sudah diukur (latensi_*.json).

Anggapan: waktu panggilan kedua tidak bergantung pada yang pertama. Bila penyedia sedang padat
anggapan ini terlalu optimistis, jadi pakai hasilnya untuk membandingkan pilihan, bukan sebagai janji.

Contoh: python eval/simulasi_cadangan.py eval/latensi_2026-12-16_1233.json
"""
import json
import math
import statistics
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
times = [r["ms"] / 1000 for path in sys.argv[1:] for r in json.loads(Path(path).read_text(encoding="utf-8"))["rincian"]
         if r["panggilan"] in (None, 1)]
print(f"{len(times)} panggilan tunggal")
print("batas cadangan | p50 | p95 | lewat 9,5 detik | panggilan kedua")
for limit in (1.5, 2.0, 2.5, 3.0, 4.0, None):
    result = sorted(min(a, limit + b) if limit and a > limit else a for a in times for b in times)
    extra = sum(t > limit for t in times) / len(times) if limit else 0
    print(f"{limit or 'mati'} | {statistics.median(result):.1f} | {result[math.ceil(.95 * len(result)) - 1]:.1f} | "
          f"{100 * sum(t > 9.5 for t in result) / len(result):.1f}% | {100 * extra:.0f}%")
