"""Tanya lewat terminal. Contoh: python src/cli.py "Berapa outstanding cabang Melati Maret 2026?" """
import argparse
import sys
import time

from rich.console import Console

from runner import Runner
from trace import Trace, result_table


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Tanya-jawab data mart (data fiktif)")
    parser.add_argument("pertanyaan", nargs="?", help="kosongkan untuk mode tanya berulang")
    parser.add_argument("--grup", choices=["manajemen", "keuangan", "operasional", "risiko"])
    parser.add_argument("--quiet", action="store_true", help="log satu baris per tahap")
    parser.add_argument("--json-log", action="store_true", help="simpan log ke logs/<tanggal>.jsonl")
    args = parser.parse_args()

    console, runner = Console(), Runner()

    def ask(question, choice=None):
        trace = Trace("quiet" if args.quiet else "full", args.json_log, console=console,
                      masking=runner.config["log_masking"])
        answer = runner.run(question, trace, args.grup, choice=choice)
        console.print()
        console.print(answer["pesan"], style="bold", markup=False)
        if args.quiet and "tabel" in answer:
            console.print(result_table(answer["tabel"]))
        if answer.get("catatan"):
            console.print(answer["catatan"], style="yellow")
        if answer["status"] == "klarifikasi":
            options = answer["klarifikasi"]["opsi"]
            for number, option in enumerate(options, 1):
                console.print(f"  {number}. {option['label']}", markup=False)
            start = time.monotonic()
            reply = input("Nomor pilihan (Enter = batal): ").strip() if sys.stdin.isatty() else ""
            if reply.isdigit() and 1 <= int(reply) <= len(options):
                picked = options[int(reply) - 1]
                ask(question, {"jenis": answer["klarifikasi"]["jenis"], "pilihan": picked["id"],
                               "label": picked["label"], "sumber": "klarifikasi",
                               "tunggu_ms": (time.monotonic() - start) * 1000})
        if answer["alternatif"]:
            console.print("Apakah maksudmu: " + ", ".join(answer["alternatif"]) + "?")

    if args.pertanyaan is not None:
        ask(args.pertanyaan)
        return
    console.print("Ketik pertanyaan, atau 'keluar' untuk selesai.")
    while True:
        try:
            question = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if question.lower() == "keluar":
            break
        if question:
            ask(question)


if __name__ == "__main__":
    main()
