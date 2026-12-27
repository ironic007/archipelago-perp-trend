"""Entrypoint tipis: salin PREDICTED.json dari direktori bot ke output."""

import os
import shutil
import sys
from pathlib import Path


def main() -> int:
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR") or Path(__file__).resolve().parent)
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR") or bot_dir)
    source = bot_dir / "PREDICTED.json"
    if not source.is_file():
        print(f"PREDICTED.json tidak ditemukan: {source}", file=sys.stderr)
        return 1
    output_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, output_dir / "PREDICTED.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
