"""Gerbang akses: siapa yang bertanya, dari divisi mana, dan apakah divisi itu boleh memakai data mart ini.

PROTOTIPE: id pengguna dikirim klien dan belum diautentikasi. Yang dipercaya hanya daftar `pengguna`
di config.yaml: grup SELALU diambil dari daftar itu, tidak pernah dari klien. Identitas klien belum
terpercaya, jadi prototipe hanya boleh dipakai di lingkungan uji dengan data dummy.
Mengganti sumber identitas cukup mengubah `identify`.
"""
from common import StageStop

LOCAL_USER = "lokal"  # CLI dan evaluasi: tidak ada identitas web, hanya grup bawaan dari config


class Access:
    def __init__(self, config):
        self.users = {u["id"]: u for u in config.get("pengguna", [])}
        self.mart = config.get("datamart") or {}
        self.admins = set((config.get("autentikasi") or {}).get("admin", []))

    def identify(self, user_id):
        """Titik penggantian autentikasi sungguhan. Sekarang: cari id di daftar config."""
        return self.users.get(user_id)

    def authorize(self, user_id, group):
        """Lolos atau StageStop. Dipanggil sebelum cache dan sebelum sanitizer."""
        if user_id == LOCAL_USER:
            known = group
        else:
            user = self.identify(user_id)
            if user is None:
                raise StageStop("Akses ditolak: pengguna tidak dikenal.", "akses_ditolak")
            if user["grup"] != group:
                raise StageStop("Akses ditolak: grup tidak sesuai dengan data pengguna.", "akses_ditolak")
            known = user["grup"]
        allowed = self.mart.get("grup_akses")
        if allowed is not None and known not in allowed:
            raise StageStop("Akses ditolak: divisi ini tidak berhak memakai data mart ini.", "akses_ditolak")

    def is_admin(self, user_id):
        return user_id in self.admins

    @staticmethod
    def recheck_answer(answer, group, metrics):
        """Hit cache jawaban harus tetap sah: metrik masih tervalidasi dan grup masih berhak."""
        metric = metrics.get(answer.get("metrik"))
        if answer.get("status") != "ok":
            return True
        return bool(metric and metric["status"] == "tervalidasi" and group in metric["grup_akses"]
                    and answer.get("versi_metrik", metric["versi"]) == metric["versi"])
