"""Assemble a portable Next build using the pinned, offline v0.4.0 engine."""

from __future__ import annotations

import argparse
import hashlib
import plistlib
import shutil
import struct
import subprocess
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

HERE = Path(__file__).resolve().parent
BASE = {
    "macos": (
        "macOS-arm64",
        "OCR2EPUB.app/Contents/Resources/",
        "f94234113979d849eded07a8a3814f208a011c941f0e6c0cff52de9022b840e0",
    ),
    "windows": (
        "Windows-x64",
        "OCR2EPUB/",
        "b171ea2e95bb1399f073cf0c5ae35d40d609681f82dbdf5c97a50d6109f0094c",
    ),
}


def install_engine(archive: Path, prefix: str, digest: str, engine: Path) -> None:
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise ValueError("Expected the original OCR2EPUB v0.4.0 release archive")
    with ZipFile(archive) as base:
        for entry in base.infolist():
            if entry.is_dir() or not entry.filename.startswith(prefix):
                continue
            name = entry.filename[len(prefix) :]
            if not name.startswith(
                (
                    "runtime/",
                    "app/resource/",
                    "app/.models/",
                    "app/THIRD_PARTY_",
                    "app/LICENSE",
                    "app/desktop/",
                )
            ):
                continue
            if name.startswith("app/desktop/") and not name.endswith("-versions.txt"):
                continue
            package = name.partition("site-packages/")[2].lower()
            if package.startswith(("streamlit", "altair", "pyarrow", "pydeck", "pandas")):
                continue
            dest = engine / name
            dest.parent.mkdir(exist_ok=True, parents=True)
            with base.open(entry) as src, dest.open("xb") as dst:
                shutil.copyfileobj(src, dst)
            if entry.external_attr >> 16 & 0o111:
                dest.chmod(0o755)
    src = HERE.parent / "src" / "ocr2epub"
    for file in src.rglob("*"):
        if file.suffix == ".py" or file.name == "py.typed":
            target = engine / "app/src/ocr2epub" / file.relative_to(src)
            target.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(file, target)
    shutil.copyfile(HERE / "worker.py", engine / "app/worker.py")


def mac_app(root: Path, binary: Path) -> None:
    contents = root / "Contents"
    executable = contents / "MacOS/ocr2epub-native"
    executable.parent.mkdir()
    shutil.copyfile(binary, executable)
    executable.chmod(0o755)
    info = dict(
        CFBundleName="OCR2EPUB Next",
        CFBundleExecutable=executable.name,
        CFBundleVersion="0.5.0",
        CFBundleShortVersionString="0.5.0",
        CFBundleIdentifier="com.yamamoto789.ocr2epub.next",
        CFBundlePackageType="APPL",
        LSMinimumSystemVersion="15.8",
        NSHighResolutionCapable=True,
        CFBundleIconFile="Next.icns",
    )
    (contents / "Info.plist").write_bytes(plistlib.dumps(info))
    data = (HERE / "src-tauri/icons/icon.png").read_bytes()
    body = b"ic09" + struct.pack(">I", len(data) + 8) + data
    (contents / "Resources/Next.icns").write_bytes(
        b"icns" + struct.pack(">I", len(body) + 8) + body
    )
    subprocess.run(["codesign", "--force", "--sign", "-", "--timestamp=none", root], check=True)
    subprocess.run(["codesign", "--verify", "--deep", "--strict", root], check=True)


def package(platform: str, base: Path, binary: Path, out: Path) -> None:
    label, prefix, digest = BASE[platform]
    mac = platform == "macos"
    root = out / ("OCR2EPUB Next.app" if mac else "OCR2EPUB Next")
    archive = out / f"OCR2EPUB-Next-{label}.zip"
    if not binary.is_file() or archive.exists() or root.exists():
        raise ValueError("Check the binary path and use a fresh output directory")
    resources = root / "Contents/Resources" if mac else root
    install_engine(base / f"OCR2EPUB-{label}.zip", prefix, digest, resources / "engine")
    if mac:
        mac_app(root, binary)
    else:
        shutil.copyfile(binary, root / "OCR2EPUB Next.exe")
        # GNU links the loader DLL. MSVC links WebView2LoaderStatic instead.
        loader = binary.with_name("WebView2Loader.dll")
        if b"webview2loader.dll" in binary.read_bytes().lower():
            shutil.copyfile(loader, root / loader.name)
    with ZipFile(archive, "x", ZIP_DEFLATED, compresslevel=4) as output:
        for file in sorted(root.rglob("*")):
            if file.is_file():
                output.write(file, file.relative_to(out))
    print(archive)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform", required=True, choices=BASE)
    for key in ("base", "binary", "out"):
        parser.add_argument("--" + key, type=Path, required=True)
    package(**vars(parser.parse_args()))
