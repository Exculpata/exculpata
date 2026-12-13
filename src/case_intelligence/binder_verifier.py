"""Offline Courtroom Binder checker. Reads bounded ZIP members without extraction."""
from hashlib import sha256
import argparse
import stat
import zipfile

FILES = ("index.html", "proof.json", "verify.py")
LIMIT = 100 * 1024 * 1024


def checksums(read):
    return "".join(f"{sha256(read(name)).hexdigest()}  {name}\n" for name in FILES).encode()


def verify(path, expected=None):
    with open(path, "rb") as stream:
        # Bound the central directory before ZipFile allocates its member list.
        end = zipfile._EndRecData(stream)
        if not end or end[zipfile._ECD_SIZE] > 4096 or stream.seek(0, 2) > LIMIT:
            return False
        stream.seek(0)
        if expected is not None and sha256(stream.read()).hexdigest() != expected:
            return False
        with zipfile.ZipFile(stream) as archive:
            if sorted(archive.namelist()) != sorted((*FILES, "SHA256SUMS")):
                return False
            if any(info.compress_type != zipfile.ZIP_STORED or info.flag_bits & 1
                   or info.orig_filename != info.filename or stat.S_ISLNK(info.external_attr >> 16)
                   for info in archive.infolist()):
                return False
            return archive.read("SHA256SUMS") == checksums(archive.read)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive")
    parser.add_argument("--sha256", help="Independently recorded SHA-256 of the ZIP")
    args = parser.parse_args()
    try:
        valid = verify(args.archive, args.sha256)
    except (OSError, RuntimeError, ValueError, zipfile.BadZipFile):
        valid = False
    if not valid:
        raise SystemExit("Verification failed. Do not rely on this copy.")
    print("ZIP checksums match. This check establishes internal integrity only.")
