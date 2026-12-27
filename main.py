"""Pengantar berkas ikatan untuk entri perps minggu pertama.

Tugas modul ini sengaja sempit: ambil PREDICTED.json dari direktori
repo bot, letakkan salinannya di direktori keluaran yang disiapkan
penyelenggara, lalu selesai dengan kode nol. Strategi dagang tinggal
di bot.py yang berjalan terpisah; di sini tidak ada keputusan pasar,
tidak ada jaringan, dan tidak ada rahasia yang disentuh.
"""

import os
import shutil
import sys
from pathlib import Path

NAMA_BERKAS_IKATAN = "PREDICTED.json"
ENV_DIREKTORI_BOT = "MAKEFUN_BOT_DIR"
ENV_DIREKTORI_KELUARAN = "MAKEFUN_OUTPUT_DIR"
CADANGAN_DIREKTORI_BOT = "/bot"
CADANGAN_DIREKTORI_KELUARAN = "/output"


def tentukan_jalur() -> tuple[Path, Path]:
    """Susun jalur sumber dan tujuan dari lingkungan proses.

    Penyelenggara menyuntikkan kedua direktori lewat variabel
    lingkungan. Nilai cadangan hanya dipakai bila suntikan itu
    absen, supaya perilaku di wadah resmi tetap sama persis.
    """
    akar_bot = Path(os.environ.get(ENV_DIREKTORI_BOT, CADANGAN_DIREKTORI_BOT))
    akar_keluaran = Path(
        os.environ.get(ENV_DIREKTORI_KELUARAN, CADANGAN_DIREKTORI_KELUARAN)
    )
    return akar_bot / NAMA_BERKAS_IKATAN, akar_keluaran / NAMA_BERKAS_IKATAN


def salin_ikatan(sumber: Path, tujuan: Path) -> int:
    """Salin berkas ikatan dan laporkan ukuran hasil salinan.

    Direktori tujuan dibuat bila belum ada. Isi berkas tidak
    ditafsirkan sama sekali: byte yang masuk adalah byte yang
    keluar, karena penyelenggara yang memvalidasi isinya.
    """
    if not sumber.is_file():
        raise FileNotFoundError(f"berkas ikatan tidak ditemukan: {sumber}")
    tujuan.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(sumber, tujuan)
    return tujuan.stat().st_size


def jalankan() -> int:
    """Jalur utama: tentukan jalur, salin, umumkan, selesai."""
    sumber, tujuan = tentukan_jalur()
    try:
        ukuran = salin_ikatan(sumber, tujuan)
    except OSError as galat:
        print(f"gagal menyalin ikatan perps: {galat}", file=sys.stderr)
        return 1
    print(f"ikatan perps tersalin ke {tujuan} ({ukuran} byte)")
    return 0


if __name__ == "__main__":
    raise SystemExit(jalankan())
