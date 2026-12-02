"""Build a cloud-init NoCloud seed ISO (volume label CIDATA) without external tools.

    uv run --with pycdlib python make_seed.py OUT.iso user-data meta-data [network-config]
"""

import sys
from io import BytesIO
from pathlib import Path

import pycdlib


def main() -> int:
    out, *files = sys.argv[1:]
    iso = pycdlib.PyCdlib()
    iso.new(interchange_level=3, joliet=3, rock_ridge="1.09", vol_ident="CIDATA")
    for i, f in enumerate(files):
        data = Path(f).read_bytes()
        name = Path(f).name
        iso.add_fp(BytesIO(data), len(data), f"/FILE{i};1", rr_name=name, joliet_path=f"/{name}")
    iso.write(out)
    iso.close()
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
