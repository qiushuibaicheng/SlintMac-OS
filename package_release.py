"""Produce source and optional ARM64 archives from a validated allow-list."""
from argparse import ArgumentParser
import gzip
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
import tarfile
import zipfile

from source_check import ROOT, regular, verify

PROGRAMS = ("rkcomp", "rkgpu_disc", "rime_query")
NATIVE = (*PROGRAMS, "music_tint.so")


def native_files(directory):
    for name in NATIVE:
        path = directory / name
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 16*1024*1024:
            raise ValueError(f"Invalid build output: {name}")
        data = path.read_bytes()
        if len(data) < 64 or data[:6] != b"\x7fELF\x02\x01" or data[18:20] != b"\xb7\0":
            raise ValueError(f"Expected a little-endian ARM64 ELF: {name}")
        yield name, data


def pointer_files(directory):
    # Require a complete package. Never recurse into a build or venv.
    names = ("__init__.py", "_native.py", "language.py", "models.py", "loop.py", "slint.abi3.so")
    root = directory / "slint"
    if directory.is_symlink() or root.is_symlink():
        raise ValueError("Linked input runtime")
    for name in names:
        path = root / name
        if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 64*1024*1024:
            raise ValueError(f"Invalid input runtime file: {name}")
        data = path.read_bytes()
        if name.endswith(".so"):
            if (data[:6] != b"\x7fELF\x02\x01" or data[16:20] != b"\x03\x00\xb7\x00"
                    or b"PyInit_slint\x00" not in data):
                raise ValueError("Expected the AArch64 Slint Python extension")
        else:
            compile(data, name, "exec")
        yield "build/pointer/slint/" + name, data


def write(out, native=None, version="dev", pointer=None):
    if not re.fullmatch(r"dev|v[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("Expected dev or a version such as v1.2.3")
    prefix = "SlintMac-OS-" + version
    files = {n: regular(ROOT, n).read_bytes() for n in sorted(verify(ROOT))}
    extra = {"build/native/" + n: data for n, data in native_files(native)} if native else {}
    if pointer:
        if not native:
            raise ValueError("--pointer requires --native")
        extra.update(pointer_files(pointer))
    out.mkdir(parents=True, exist_ok=True)
    source = out / (prefix+"-source.zip")
    outputs = [source]
    if extra:
        outputs.append(out / (prefix+"-rk3528-arm64.tar.gz"))
    sums = out / "SHA256SUMS"
    if any(p.exists() or p.is_symlink() for p in outputs+[sums]):
        raise FileExistsError("Use a fresh release directory")
    with zipfile.ZipFile(source, "x") as z:
        for n, data in files.items():
            item = zipfile.ZipInfo(prefix+"/"+n)
            item.create_system = 3
            item.external_attr = (0o100755 if n.endswith(".sh") else 0o100644) << 16
            z.writestr(item, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    if extra:
        with outputs[-1].open("xb") as dest, gzip.GzipFile(
                filename="", mode="wb", fileobj=dest, mtime=0) as gz, tarfile.open(
                fileobj=gz, mode="w", format=tarfile.USTAR_FORMAT) as tar:
            for n, data in (files | extra).items():
                item = tarfile.TarInfo(prefix+"/"+n)
                item.mode = 0o755 if n.endswith(".sh") or (n in extra and Path(n).name in PROGRAMS) else 0o644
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
    parser.add_argument("--version", default="dev", help="archive label, e.g. v1.2.3 (default: dev)")
    parser.add_argument("--pointer", type=Path, help="Optimized Slint package produced by tools/build_pointer.py")
    args = parser.parse_args()
    write(args.out, args.native, args.version, args.pointer)
