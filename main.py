#!/usr/bin/env python3
"""Sandbox entrypoint: copy PREDICTED.json to the output directory.

The grader runs this offline twice and expects byte-identical output, so
the copy is a plain byte transfer with no timestamps or reformatting.
Source is PREDICTED.json beside this file (the sandbox mounts the repo at
/bot). Destination is the first CLI argument, else $OUTPUT_DIR, else
/output.
"""

import os
import sys


def main(argv):
    here = os.path.dirname(os.path.abspath(__file__))
    source = os.path.join(here, "PREDICTED.json")
    if not os.path.exists(source):
        source = "/bot/PREDICTED.json"
    if len(argv) > 1:
        out_dir = argv[1]
    else:
        out_dir = os.environ.get("OUTPUT_DIR", "/output")
    os.makedirs(out_dir, exist_ok=True)
    destination = os.path.join(out_dir, "PREDICTED.json")
    with open(source, "rb") as src:
        payload = src.read()
    with open(destination, "wb") as dst:
        dst.write(payload)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
