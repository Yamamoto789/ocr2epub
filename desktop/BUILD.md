# Rebuilding the desktop release packages

Build on Apple Silicon with Xcode Command Line Tools, a relocatable CPython 3.12 and Zig 0.13. The macOS build copies the active virtual environment. Use a clean environment containing only the application and runtime dependencies. Do not install the project’s development extras into it. Keep the original model and language packs outside version control.

From the repository root, set DEPS and OUT to separate absolute paths. Use a new output folder. Populate the two wheel directories with the commands below. Download the official [Python 3.12.10 embedded AMD64 archive](https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip) into the dependencies folder as `python-win.zip`. The builder checks the archive, Windows wheels, Mac OCR binding and model against pinned digests.

```sh
python3.12 -m venv "$OUT/venv"
"$OUT/venv/bin/python" -m pip install -c desktop/mac-versions.txt -e '.[ui,local-lm]'
"$OUT/venv/bin/python" -m pip download --only-binary=:all: --no-deps -d "$DEPS/mac" tesserocr==2.13.0
"$OUT/venv/bin/python" -m pip download --only-binary=:all: --no-deps --platform win_amd64 --python-version 312 --abi cp312 -d "$DEPS/win" -r desktop/windows-versions.txt
"$OUT/venv/bin/python" -B desktop/build.py macos "$OUT" "$DEPS" --zip
"$OUT/venv/bin/python" -B desktop/build.py windows "$OUT" "$DEPS" --zip
```

The source inputs include five traineddata files and configs/tsv in `resource/tessdata_fast` plus the two pinned model files in `.models/bert-base-chinese`. See LOCAL-PROOF.md. Never package the repository root. Test the ZIP after extraction on each target platform, including an installation path containing spaces and Chinese characters. The self-test commands are in README.md in this folder. The output includes local Python source code. The Windows launcher checks for the system Microsoft C++ runtime. Keep the dependency source archives and checksum file together with the binary downloads. See THIRD_PARTY_NOTICES.md.
