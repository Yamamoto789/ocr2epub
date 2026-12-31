"""Build offline desktop packages in a new staging directory (see README.md)."""

from __future__ import annotations

import argparse
import hashlib
import plistlib
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
VERSION = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
LANGUAGES = ("chi_sim", "chi_tra", "chi_sim_vert", "chi_tra_vert", "eng")
EMBED_SHA256 = "4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3"


def copy(source: Path, dest: Path) -> None:
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, dest)
    shutil.copymode(source, dest)


def stage_app(app: Path) -> None:
    sys.path.insert(0, str(REPO / "src"))
    from ocr2epub.local_lm import MODEL_FILES

    for path in (REPO / "src/ocr2epub").rglob("*.py"):
        copy(path, app / path.relative_to(REPO))
    for name in (
        "streamlit_app.py",
        "proof_app.py",
        ".streamlit/config.toml",
        "LICENSE",
        "src/ocr2epub/py.typed",
        "resource/tessdata_fast/configs/tsv",
        "THIRD_PARTY_LICENSES/PyMuPDF-COPYING",
        "desktop/README.md",
        "THIRD_PARTY_LICENSES/AGPL-3.0.txt",
        "THIRD_PARTY_NOTICES.md",
        "desktop/mac-versions.txt",
        "desktop/windows-versions.txt",
    ):
        copy(REPO / name, app / name)
    for lang in LANGUAGES:
        file = Path("resource/tessdata_fast") / f"{lang}.traineddata"
        copy(REPO / file, app / file)
    for model, checksum in MODEL_FILES.items():
        file = Path(".models/bert-base-chinese") / model
        if hashlib.sha256((REPO / file).read_bytes()).hexdigest() != checksum:
            raise ValueError(f"Unexpected BERT file: {file}")
        copy(REPO / file, app / file)
    copy(HERE / "desktop_entry.py", app / "desktop_entry.py")
    copy(HERE / "README.md", app / "README.txt")


def wheel(path: Path, dest: Path) -> None:
    with ZipFile(path) as archive:
        for entry in archive.infolist():
            p = Path(entry.filename)
            if p.is_absolute() or ".." in p.parts:
                raise ValueError(p)
            if entry.is_dir() or {"tests", "test", "__pycache__"}.intersection(p.parts):
                continue
            if p.parts[0].endswith(".data"):
                if p.parts[1] not in {"purelib", "platlib"}:
                    continue
                p = p.relative_to(*p.parts[:2])
            target = dest / p
            target.parent.mkdir(exist_ok=True, parents=True)
            with archive.open(entry) as src, target.open("wb") as out:
                shutil.copyfileobj(src, out)


def windows(root: Path, deps: Path, zig: str) -> None:
    runtime = root / "runtime"
    embed = deps / "python-win.zip"
    if hashlib.sha256(embed.read_bytes()).hexdigest() != EMBED_SHA256:
        raise ValueError("Expected official Python 3.12.10 Windows embedded AMD64")
    with ZipFile(embed) as archive:
        archive.extractall(runtime)
    (runtime / "python312._pth").write_text(
        "python312.zip\n.\nLib/site-packages\n../app\n../app/src\nimport site\n", encoding="ascii"
    )
    site = runtime / "Lib/site-packages"
    for name in (HERE / "windows-wheels.txt").read_text().splitlines():
        checksum, filename = name.split()
        path = deps / "win" / filename
        if hashlib.sha256(path.read_bytes()).hexdigest() != checksum:
            raise ValueError(filename)
        wheel(path, site)
    subprocess.run(
        [
            zig,
            "cc",
            "-target",
            "x86_64-windows-gnu",
            "-municode",
            "-Wl,--subsystem,windows",
            "-Os",
            "-s",
            HERE / "windows_launcher.c",
            "-o",
            root / "OCR2EPUB.exe",
        ],
        check=True,
    )
    copy(HERE / "README.md", root / "README.txt")
    stage_app(root / "app")


def macos(root: Path, deps: Path) -> None:
    contents = root / "Contents"
    resources = contents / "Resources"
    runtime = resources / "runtime"
    base = Path(sys.base_prefix)
    lib = Path("lib/python3.12")
    copy(base / "bin/python3.12", runtime / "bin/python3.12")
    ignore = shutil.ignore_patterns(
        "site-packages",
        "test",
        "tests",
        "__pycache__",
        "*.pyc",
        "pip",
        "pip-*.dist-info",
        "__editable__*",
        "ocr2epub-*.dist-info",
        "direct_url.json",
        ".DS_Store",
        "idlelib",
        "ensurepip",
        "tkinter",
    )
    shutil.copytree(base / lib, runtime / lib, ignore=ignore, copy_function=copy)
    site = runtime / lib / "site-packages"
    shutil.copytree(
        Path(sys.prefix) / lib / "site-packages", site, ignore=ignore, copy_function=copy
    )
    binding = deps / "mac/tesserocr-2.13.0-cp312-cp312-macosx_15_0_arm64.whl"
    if (
        hashlib.sha256(binding.read_bytes()).hexdigest()
        != "9a172c4ec8d2eca0236bac569c8355a11b7210e34b3bc41c0d9874b9b3b19b8f"
    ):
        raise ValueError("Unexpected macOS tesserocr wheel")
    wheel(binding, site)
    stage_app(resources / "app")
    (contents / "MacOS").mkdir()
    subprocess.run(
        [
            "clang",
            "-arch",
            "arm64",
            "-mmacosx-version-min=15.8",
            "-fobjc-arc",
            "-framework",
            "Foundation",
            HERE / "mac_launcher.m",
            "-o",
            contents / "MacOS/OCR2EPUB",
        ],
        check=True,
    )
    info = dict(
        CFBundleExecutable="OCR2EPUB",
        CFBundleIdentifier="com.yamamoto789.ocr2epub",
        CFBundleName="OCR2EPUB",
        CFBundlePackageType="APPL",
        CFBundleVersion=VERSION,
        CFBundleShortVersionString=VERSION,
        LSMinimumSystemVersion="15.8",
        LSUIElement=True,
    )
    (contents / "Info.plist").write_bytes(plistlib.dumps(info))
    for path in (site / "tesserocr").rglob("*"):
        if path.suffix in {".dylib", ".so"}:
            path.chmod(0o755)
    sign(root)


def sign(root: Path) -> None:
    subprocess.run(["codesign", "--force", "--sign", "-", "--timestamp=none", root], check=True)
    subprocess.run(["codesign", "--verify", "--deep", "--strict", root], check=True)


def archive(root: Path, output: Path) -> None:
    with ZipFile(output, "x", compression=ZIP_DEFLATED, compresslevel=5) as zipfile:
        for path in sorted(root.rglob("*")):
            if path.is_file():
                zipfile.write(path, path.relative_to(root.parent))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("platform", choices=["windows", "macos"])
    parser.add_argument("output", type=Path)
    parser.add_argument("deps", type=Path)
    parser.add_argument("--zig", default="zig")
    parser.add_argument("--zip", action="store_true")
    args = parser.parse_args()
    win = args.platform == "windows"
    root = args.output / ("OCR2EPUB" if win else "OCR2EPUB.app")
    root.mkdir(parents=True, exist_ok=False)
    if win:
        windows(root, args.deps, args.zig)
    else:
        macos(root, args.deps)
    if args.zip:
        archive(
            root, args.output / ("OCR2EPUB-Windows-x64.zip" if win else "OCR2EPUB-macOS-arm64.zip")
        )
