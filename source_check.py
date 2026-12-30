"""Check an explicit source manifest, test in isolation or prepare a device directory.

Standard library only. No network or services. Only --stage writes a persistent directory.
"""
import argparse
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
MANIFEST = "PUBLIC_FILES.txt"
SOURCE = {".py", ".c", ".h", ".slint", ".sh", ".js", ".cjs", ".ps1", ".rs"}
ICONS = frozenset("activity apps controls douyin editor files focus home inbox menu movie music "
                  "muted photos power settings sound sun video wifi".split())
SENSITIVE = re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----|"
                       r"#v1\.[A-Za-z0-9_-]{43}\.[a-f0-9]{64}|"
                       r'"(?:pin|publicKey|key)"\s*:\s*"[A-Za-z0-9+/=_-]{64,}"')
PRIVATE_ADDRESS = re.compile(r"(?<![\d.])(?:10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])|192\.168)"
                     r"(?:\.\d{1,3}){2}(?![\d.]|/\d)")
WORKFLOW = ".github/workflows/checks.yml"
MODULES = {"desktop", "input", "music", "music/sources", "sharing", "system", "video"}
BOARD = {"board/cd1000/"+name for name in ("README.md", "display_guard.py",
         "test_display_guard.py", "slint-display-guard.service")}
CONFIG = {"config/"+name for name in ("native-xorg.conf", "native_xsession.sh",
          "phone-kb.service", "rkplay_session.sh", "start.html")}
SUPPORT = {".gitignore", ".gitattributes", MANIFEST, "requirements.txt", "LICENSE", WORKFLOW,
           "README.md", "SECURITY.md", "docs/RELEASE.md", "docs/BUILD.md", "docs/THIRD_PARTY.md",
           "package_release.py", "source_check.py", "tools/check_device.py", "tools/build_pointer.py",
           "native/fb_damage.rs", "native/pointer_batch.rs", "benchmarks/bench_pointer.rs",
           "src/music/sources/lx_api.js", "ui/assets/lyric-scenes.zst", "ui/assets/dock.rgba",
           "ui/assets/horizon.svg", "ui/assets/horizon.png", "ui/assets/focus.svg",
           "tools/artwork/pack_dock.ps1", "tools/lyric-mv/build_horizon.cjs",
           "tools/lyric-mv/build_lyric_scenes.cjs", "tools/lyric-mv/package-lock.json",
           "tools/lyric-mv/package.json", "tools/lyric-mv/.gitignore"} | CONFIG | BOARD


def allowed(name):
    # A matching path must also be listed explicitly in PUBLIC_FILES.txt.
    if name in SUPPORT:
        return True
    directory, _, file = name.rpartition("/")
    if directory == "ui/assets":
        return file.endswith(".png") and file[:-4] in ICONS
    if directory.startswith("src/") and directory[4:] in MODULES:
        return bool(re.fullmatch(r"[a-z][a-z0-9_]*\.py", file))
    if directory.startswith("tests/") and directory[6:] in MODULES | {"tools"}:
        return bool(re.fullmatch(r"test_[a-z0-9_]+\.py", file))
    return bool(re.fullmatch(
        r"ui/[a-z0-9_]+\.slint|native/[a-z0-9_]+\.[ch]|tests/native/test_[a-z0-9_]+\.c|"
        r"benchmarks/(bench_[a-z0-9_]+\.(py|c)|make_mv\.py)|"
        r"scripts/(build|check)_[a-z0-9_]+\.sh|tools/artwork/build_[a-z0-9_]+\.py", name))


def regular(root, name):
    if not allowed(name):
        raise ValueError(f"Unsupported source path: {name!r}")
    file = root / name
    for part in file.relative_to(root).parts:
        root = root / part
        if root.is_symlink() or getattr(root, "is_junction", lambda: False)():
            raise ValueError(f"Link in source path: {name}")
    if not file.is_file():
        raise ValueError(f"Missing file: {name}")
    return file


def review_text(name, text):
    # Diagnostics must identify the file without echoing any credential.
    if SENSITIVE.search(text):
        raise ValueError(f"Possible private key or pairing data in {name}")
    if not Path(name).name.startswith(("test_", "bench_")) and PRIVATE_ADDRESS.search(text):
        raise ValueError(f"Review private network address in {name}")


def source_files(root):
    # Detect omissions, but never populate a release from a directory scan.
    for path in root.iterdir():
        if path.is_file() and path.suffix in SOURCE:
            yield path.name
    for folder in ("src", "ui", "native", "config", "scripts", "benchmarks", "tests", "tools", "board"):
        for base, dirs, files in os.walk(root / folder):
            dirs[:] = [d for d in dirs if d not in {"node_modules", "__pycache__", ".venv", ".git"}]
            for file in files:
                if Path(file).suffix in SOURCE:
                    yield (Path(base) / file).relative_to(root).as_posix()


def layout(names, dev=False):
    """Map source paths to the launcher's existing on-device layout."""
    files = {}
    for name in names:
        if not allowed(name):
            raise ValueError(f"Unsupported source path: {name!r}")
        if name == "ui/assets/lyric-scenes.zst":
            target = "lyric-scenes.zst"
        elif name.startswith("ui/"):
            target = name[3:]
        elif name.startswith("src/") or name in CONFIG or name == "tools/check_device.py":
            target = Path(name).name
        elif name in {"requirements.txt", "LICENSE"}:
            target = name
        elif dev and name.startswith(("benchmarks/", "tests/", "native/")):
            target = Path(name).name
        elif dev and (name in BOARD or name == "source_check.py"):
            target = name
        else:
            continue
        if target in files:
            raise ValueError(f"Duplicate runtime path {target}: {files[target]} and {name}")
        files[target] = name
    return files


def stage(root, names, dest, dev=False):
    files = layout(names, dev)
    # Always start with a fresh folder. Never merge with a live installation.
    dest.mkdir(parents=True, exist_ok=False)
    for target, name in files.items():
        path = dest / target
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(regular(root, name), path)
        path.chmod(0o755 if name.endswith(".sh") else 0o644)
    return len(files)


def verify(root):
    names = regular(root, MANIFEST).read_text("utf8").splitlines()
    selected = set(names)
    if len(names) != len(selected) or "" in selected:
        raise ValueError("Empty or repeated manifest entry")
    expected = SUPPORT | set(source_files(root)) | {
        "ui/app.slint", "src/desktop/main.py", "src/system/launcher.py",
        "native/rkcomp.c", "scripts/build_release.sh", "scripts/check_mv.sh"}
    for name in names:
        path = regular(root, name)
        if path.suffix in {".png", ".rgba", ".zst"}:
            continue
        text = path.read_text("utf8")
        review_text(name, text)
        if path.suffix == ".sh" and b"\r" in path.read_bytes():
            raise ValueError(f"Shell files require LF: {name}")
        if path.suffix in (".c", ".h"):
            expected.update("native/" + inc for inc in
                            re.findall(r'^\s*#\s*include\s*"([^"]+)"', text, re.M))
        if path.suffix == ".slint":
            expected.update("ui/" + art for art in re.findall(r'@image-url\(\s*"([^"]+)"', text))
            expected.update("ui/" + inc for inc in re.findall(r'\bfrom\s+"([^"]+\.slint)"', text)
                            if inc != "std-widgets.slint")
        if path.suffix == ".py":
            compile(path.read_bytes(), name, "exec")
    missing = expected - selected
    if missing:
        raise ValueError(f"Review missing manifest entries: {sorted(missing)}")
    layout(names, dev=True)
    if (root / "ui/assets/dock.rgba").stat().st_size != 4 * (8 * 224**2 + 192**2):
        raise ValueError("Unexpected Dock layout. Check tools/artwork/pack_dock.ps1 -Check")
    with (root / "ui/assets/horizon.png").open("rb") as wallpaper:
        if wallpaper.read(24) != b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" + struct.pack(">II", 2048, 1536):
            raise ValueError("Expected a native 2048x1536 horizon.png")
    return names


def check_index(root, names):
    # Read only. Never infer the public set from the Git index or a parent repo.
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root)
    if git("rev-parse", "--show-prefix").strip():
        raise ValueError("Run --git only in a standalone project repository")
    paths = set()
    for item in git("ls-files", "--stage", "-z").split(b"\0"):
        if item:
            metadata, raw = item.split(b"\t", 1)
            mode, _, stage = metadata.split()
            if mode not in (b"100644", b"100755") or stage != b"0":
                raise ValueError("The index contains a link, submodule or unresolved merge")
            paths.add(raw.decode("utf8"))
    if paths != set(names):
        raise ValueError(f"Review index vs. manifest: {sorted(paths.symmetric_difference(names))}")
    if subprocess.run(["git", "diff", "--quiet", "--no-ext-diff", "--"], cwd=root).returncode:
        raise ValueError("Working files differ from the index. Review changes before testing")


def run(names, tests, ui):
    with tempfile.TemporaryDirectory(prefix="slint-source-") as tmp:
        dest = Path(tmp) / "runtime"
        stage(ROOT, names, dest, dev=tests)
        command = [sys.executable, "-B", "-I"]
        if tests:
            subprocess.run(command + ["-S", "-m", "unittest", "discover", "-s", ".",
                                      "-p", "test_*.py", "-q"], cwd=dest, check=True)
            subprocess.run(command + ["-S", "-m", "unittest", "discover", "-s", "board/cd1000",
                                      "-p", "test_*.py", "-q"], cwd=dest, check=True)
        if ui:
            for mode in ("cupertino-dark", "cupertino-light"):
                subprocess.run(command + ["-c", 'import slint, sys; '
                               'slint.load_file("app.slint", style=sys.argv[1]).SlintOS', mode],
                               cwd=dest, check=True)
            print("SlintOS compiled without private media")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--test", action="store_true", help="run unit tests from a temporary tree")
    parser.add_argument("--ui", action="store_true", help="compile Slint UI without launching a window")
    parser.add_argument("--git", action="store_true", help="also check the standalone repository index")
    parser.add_argument("--stage", type=Path, metavar="DIR", help="prepare a new runtime directory")
    parser.add_argument("--dev", action="store_true", help="include tests, benchmarks and C sources in --stage")
    args = parser.parse_args()
    if args.dev and not args.stage:
        parser.error("--dev requires --stage DIR")
    try:
        names = verify(ROOT)
        if args.git:
            check_index(ROOT, names)
        print(f"Source manifest OK ({len(names)} files)", flush=True)
        if args.test or args.ui:
            run(names, args.test, args.ui)
        if args.stage:
            count = stage(ROOT, names, args.stage, args.dev)
            print(f"Prepared {count} files in {args.stage}")
    except (SyntaxError, OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"Check failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
