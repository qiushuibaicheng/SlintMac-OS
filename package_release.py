"""Produce source and optional ARM64 archives from a validated allow-list."""
from argparse import ArgumentParser
import gzip
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import tarfile
import zipfile

from source_check import ROOT, regular, verify

NAME = "SlintMac-OS-v0.1.0"
NATIVE = ("rkcomp", "music_tint.so", "rime_query")


def native_files(directory):
    for name in NATIVE:
        path = directory / name
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 16*1024*1024:
            raise ValueError(f"Invalid build output: {name}")
        data = path.read_bytes()
        if len(data) < 64 or data[:6] != b"\x7fELF\x02\x01" or data[18:20] != b"\xb7\0":
            raise ValueError(f"Expected a little-endian ARM64 ELF: {name}")
        yield name, data


def write(out, native=None):
    files = {n: regular(ROOT, n).read_bytes() for n in sorted(verify(ROOT))}
    extra = dict(native_files(native)) if native else {}
    out.mkdir(parents=True, exist_ok=True)
    source = out / (NAME+"-source.zip")
    outputs = [source]
    if extra:
        outputs.append(out / (NAME+"-rk3528-arm64.tar.gz"))
    sums = out / "SHA256SUMS"
    if any(p.exists() or p.is_symlink() for p in outputs+[sums]):
        raise FileExistsError("Use a fresh release directory")
    with zipfile.ZipFile(source, "x") as z:
        for n, data in files.items():
            item = zipfile.ZipInfo(NAME+"/"+n)
            item.create_system = 3
            item.external_attr = (0o100755 if n.endswith(".sh") else 0o100644) << 16
            z.writestr(item, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    if extra:
        with outputs[-1].open("xb") as dest, gzip.GzipFile(
                filename="", mode="wb", fileobj=dest, mtime=0) as gz, tarfile.open(
                fileobj=gz, mode="w", format=tarfile.USTAR_FORMAT) as tar:
            for n, data in (files | extra).items():
                item = tarfile.TarInfo(NAME+"/"+n)
                item.mode = 0o755 if n.endswith(".sh") or n in ("rkcomp","rime_query") else 0o644
                item.size = len(data)
                tar.addfile(item, BytesIO(data))
    with sums.open("x", encoding="ascii", newline="\n") as f:
        for path in outputs:
            print(sha256(path.read_bytes()).hexdigest(), path.name, sep="  ", file=f)
            print(path.name, path.stat().st_size)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--native", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    write(args.out, args.native)
