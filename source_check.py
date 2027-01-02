"""Check an explicit source manifest, then test a temporary clean tree.

Standard library only. No publishing, service startup or permanent output.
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
SOURCE = {".py", ".c", ".h", ".slint", ".sh"}
# Pairing and the private SSH projection are independent of the desktop build.
LOCAL_ONLY = {"pair_linkpad.py", "projection_desktop.py", "projection_session.sh",
              "projection_start.sh", "projection_x11.c", "projection_viewer.pyw"}
ICONS = frozenset("activity apps browser controls douyin editor files focus home inbox menu movie music "
                  "muted photos power remote settings sound sun video wifi".split())
SENSITIVE = re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----|"
                       r"#v1\.[A-Za-z0-9_-]{43}\.[a-f0-9]{64}|"
                       r'"(?:pin|publicKey|key)"\s*:\s*"[A-Za-z0-9+/=_-]{64,}"')
PEER_IP = re.compile(r"(?<![\d.])(?:10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])|192\.168)"
                     r"(?:\.\d{1,3}){2}(?![\d.]|/\d)")
WORKFLOW = ".github/workflows/checks.yml"
TOOLS = {"package-lock.json", "package.json", "build_lyric_scenes.cjs", "build_horizon.cjs", ".gitignore"}
SUPPORT = {".gitignore", ".gitattributes", MANIFEST, "requirements.txt", "pack_dock.ps1",
           "native-xorg.conf", "browser-fbdev.conf", "phone-kb.service", "start.html", "lx_api.js", "lyric-scenes.zst",
           "LICENSE", "README.md", "SECURITY.md", "THIRD_PARTY.md", "CONTRIBUTING.md", WORKFLOW}


def allowed(name):
    # Never use globs to select project files. Only accept reviewed relative names.
    if name in LOCAL_ONLY:
        return False
    if name in SUPPORT:
        return True
    if re.fullmatch(r"[a-z0-9_]+\.[a-z]+", name):
        return Path(name).suffix in SOURCE
    if name.startswith("lyric-mv-tools/"):
        return name.split("/", 1)[1] in TOOLS
    return (name in {"assets/horizon.svg", "assets/horizon.png", "assets/focus.svg", "assets/dock.rgba"}
            or (name.startswith("assets/") and name.endswith(".png") and name[7:-4] in ICONS))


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
    if name.startswith(("linkpad_", "rklink", "computer.slint")) and PEER_IP.search(text):
        raise ValueError(f"Use a local peer profile instead of a device address in {name}")


def verify(root):
    names = regular(root, MANIFEST).read_text("utf8").splitlines()
    selected = set(names)
    if len(names) != len(selected) or "" in selected:
        raise ValueError("Empty or repeated manifest entry")
    expected = {MANIFEST, "source_check.py", "README.md", ".gitignore", ".gitattributes",
                "app.slint", "main.py", "launcher.py", "assets/dock.rgba", "lyric-scenes.zst",
                "assets/horizon.png", "assets/horizon.svg", "lyric-mv-tools/build_horizon.cjs"}
    expected.update(p.name for p in root.iterdir() if p.suffix in SOURCE and p.name not in LOCAL_ONLY)
    for name in names:
        path = regular(root, name)
        if path.suffix in SOURCE or path.suffix in {".md", ".ps1", ".js", ".service"}:
            text = path.read_text("utf8")
            review_text(name, text)
        if path.suffix == ".sh" and b"\r" in path.read_bytes():
            raise ValueError(f"Shell files require LF: {name}")
        if path.suffix in (".c", ".h"):
            expected.update(re.findall(r'^\s*#\s*include\s*"([^"]+)"', text, re.M))
        if path.suffix == ".slint":
            expected.update(re.findall(r'@image-url\(\s*"([^"]+)"', text))
            expected.update(re.findall(r'\bfrom\s+"([^"]+\.slint)"', text))
        if path.suffix == ".py":
            compile(path.read_bytes(), name, "exec")
    missing = expected - selected - {"std-widgets.slint"}
    if missing:
        raise ValueError(f"Review missing manifest entries: {sorted(missing)}")
    if (root / "assets/dock.rgba").stat().st_size != 4 * (8 * 224**2 + 192**2):
        raise ValueError("Unexpected Dock layout. Check pack_dock.ps1 -Check")
    with (root / "assets/horizon.png").open("rb") as wallpaper:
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


def run(names, tests, ui, linkpad=False):
    with tempfile.TemporaryDirectory(prefix="slint-source-") as tmp:
        dest = Path(tmp)
        for name in names:
            path = dest / name
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(regular(ROOT, name), path)
        verify(dest)
        command = [sys.executable, "-B", "-I"]
        # The hardware loopback suite is opt-in outside a source check. An
        # inherited path must never execute a local binary in this clean tree.
        env = {k: v for k, v in os.environ.items() if k != "RKLINK_BINARY"}
        if tests:
            subprocess.run(command + ["-S", "-m", "unittest", "discover", "-s", ".",
                                      "-p", "test_*.py", "-q"], cwd=tmp, check=True, env=env)
        if linkpad:
            subprocess.run(command + ["-c", "from PIL import Image, ImageFont, _imagingft; "
                                      "from cryptography.hazmat.primitives.asymmetric import ec"],
                           cwd=tmp, check=True, env=env)
            subprocess.run(command + ["-m", "unittest", "discover", "-s", ".",
                                      "-p", "test_linkpad_*.py", "-q"], cwd=tmp, check=True, env=env)
        if ui:
            for mode in ("cupertino-dark", "cupertino-light"):
                subprocess.run(command + ["-c", 'import slint, sys; '
                               'slint.load_file("app.slint", style=sys.argv[1]).SlintOS', mode],
                               cwd=tmp, check=True)
            print("SlintOS compiled without private media")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--test", action="store_true", help="run unit tests from a temporary tree")
    parser.add_argument("--ui", action="store_true", help="compile Slint UI without launching a window")
    parser.add_argument("--linkpad", action="store_true",
                        help="run offline LinkPad suite with Pillow and cryptography")
    parser.add_argument("--git", action="store_true", help="also check the standalone repository index")
    args = parser.parse_args()
    try:
        names = verify(ROOT)
        if args.git:
            check_index(ROOT, names)
        print(f"Source manifest OK ({len(names)} files)", flush=True)
        if args.test or args.ui or args.linkpad:
            run(names, args.test, args.ui, args.linkpad)
    except (SyntaxError, OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"Check failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
