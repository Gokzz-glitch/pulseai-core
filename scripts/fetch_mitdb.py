"""Download the MIT-BIH Arrhythmia Database used by the benchmarks.

The dataset (~73 MB zipped) is not stored in git. It is open data from
PhysioNet under the ODC-By 1.0 licence:
https://physionet.org/content/mitdb/1.0.0/

    python scripts/fetch_mitdb.py
"""
import pathlib
import shutil
import sys
import tempfile
import urllib.request
import zipfile

URL = ("https://physionet.org/static/published-projects/mitdb/"
       "mit-bih-arrhythmia-database-1.0.0.zip")
ROOT = pathlib.Path(__file__).resolve().parents[1]
TARGET = ROOT / "mit-bih-arrhythmia-database-1.0.0"


def main():
    if (TARGET / "100.dat").is_file() and (TARGET / "234.dat").is_file():
        print(f"MIT-BIH already present at {TARGET}")
        return 0
    print(f"Downloading {URL} ...")
    with tempfile.TemporaryFile() as tmp:
        with urllib.request.urlopen(URL, timeout=600) as resp:
            shutil.copyfileobj(resp, tmp)
        tmp.seek(0)
        with zipfile.ZipFile(tmp) as archive:
            for name in archive.namelist():  # refuse path traversal
                if not (ROOT / name).resolve().is_relative_to(ROOT):
                    raise SystemExit(f"unsafe path in archive: {name}")
            archive.extractall(ROOT)
    if not (TARGET / "100.dat").is_file():
        raise SystemExit(f"download finished but {TARGET} looks incomplete")
    print(f"Installed MIT-BIH into {TARGET}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
