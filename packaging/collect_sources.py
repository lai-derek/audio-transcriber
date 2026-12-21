"""Download pinned library sources and prepare local binary-release materials."""

from __future__ import annotations

import argparse
import hashlib
import json
import tarfile
import tomllib
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


CHROMIUM = ("src", "3rdparty", "chromium")
# Folders of Chromium source that hold tests, tools and docs rather than shipped code;
# a license file found there by name alone is not a notice for the app.
NOT_SHIPPED = {
    "test",
    "tests",
    "testing",
    "testdata",
    "test_data",
    "unittests",
    "tools",
    "docs",
    "doc",
    "examples",
    "example",
    "samples",
    "build",
    "buildtools",
    "benchmarks",
}


def _named_notice(parts: tuple[str, ...]) -> bool:
    """The file-name rule used for Qt's own modules and the other archives."""
    name = parts[-1].lower()
    license_file = name.startswith(("license", "copying", "copyright", "notice"))
    in_licenses = len(parts) >= 3 and parts[1] == "LICENSES" and name.endswith(".txt")
    return license_file or in_licenses or name == "qt_attribution.json"


def _chromium_path(parts: tuple[str, ...]) -> tuple[str, ...] | None:
    """The path below src/3rdparty/chromium, or None for a file outside it."""
    inner = parts[1:]  # Below the archive's top folder.
    if inner[: len(CHROMIUM)] != CHROMIUM:
        return None
    return inner[len(CHROMIUM) :]


def readme_fields(text: str) -> dict[str, str]:
    """The "Name: value" header of a README.chromium (up to its first blank field)."""
    fields: dict[str, str] = {}
    for line in text.splitlines():
        key, colon, value = line.partition(":")
        if colon and key.strip() and " " not in key.strip().replace(" ", "", 1):
            fields.setdefault(key.strip().lower(), value.strip())
    return fields


def readme_license_files(folder: tuple[str, ...], text: str) -> list[tuple[str, ...]] | None:
    """The license files a README.chromium names, relative to Chromium's source root;
    None when the component is marked as not shipped."""
    fields = readme_fields(text)
    if fields.get("shipped", "yes").lower() == "no":
        return None
    files = []
    for entry in fields.get("license file", "").split(","):
        entry = entry.strip()
        if not entry or entry.upper() in ("NOT_SHIPPED", "NONE", "N/A"):
            continue
        if entry.startswith("//"):
            relative = tuple(part for part in entry[2:].split("/") if part)
        elif entry.startswith("/"):
            relative = tuple(part for part in entry[1:].split("/") if part)
        else:
            relative = folder + tuple(part for part in entry.split("/") if part)
        if ".." in relative or not relative:
            continue
        files.append(relative)
    return files


def _chromium_plan(archive: Path) -> tuple[set[tuple[str, ...]], set[tuple[str, ...]], dict]:
    """First pass over Qt WebEngine: each README.chromium's license files, the folders
    those READMEs cover, and the READMEs' text."""
    wanted: set[tuple[str, ...]] = set()
    covered: set[tuple[str, ...]] = set()
    readmes: dict[tuple[str, ...], str] = {}
    with tarfile.open(archive, mode="r|*") as source:
        for member in source:
            parts = Path(member.name).parts
            inner = _chromium_path(parts)
            if inner is None or not member.isfile() or inner[-1] != "README.chromium":
                continue
            stream = source.extractfile(member)
            if stream is None:
                raise RuntimeError(f"Unreadable README.chromium: {member.name}")
            text = stream.read().decode("utf-8", errors="replace")
            folder = inner[:-1]
            readmes[folder] = text
            files = readme_license_files(folder, text)
            if files is None or files:
                covered.add(folder)  # A README naming no file leaves the name rule.
                wanted.update(files or ())
    return wanted, covered, readmes


def _covered(inner: tuple[str, ...], covered: set[tuple[str, ...]]) -> bool:
    return any(inner[:length] in covered for length in range(len(inner)))


def chromium_notice(
    inner: tuple[str, ...], wanted: set[tuple[str, ...]], covered: set[tuple[str, ...]]
) -> bool:
    """Whether a file below src/3rdparty/chromium is a notice: a license file a
    README.chromium names, or, where no README.chromium covers the folder, a file the
    name rule picks outside test, tool and docs folders."""
    if inner in wanted:
        return True
    if _covered(inner, covered) or any(part.lower() in NOT_SHIPPED for part in inner[:-1]):
        return False
    return _named_notice(("", "", *inner))


def notices(archives: list[Path]) -> str:
    parts = [
        "Qt / PySide and third-party source notices\n",
        "Copyright (C) The Qt Company Ltd. and other contributors.\n",
        "The following attribution and license files come from the supplied upstream sources.\n",
        "They include notices for source tools and optional components as well as libraries.\n",
        "Chromium's notices in Qt WebEngine are the license files each component's\n",
        "README.chromium names.\n",
        "Qt's FFmpeg DLLs report 9.0.2; see LIBRARY_BUILD.md for their source and build.\n",
    ]
    for archive in archives:
        chromium = archive.name.startswith("qtwebengine-everywhere-src-")
        wanted, covered, _ = _chromium_plan(archive) if chromium else (set(), set(), {})
        with tarfile.open(archive, mode="r|*") as source:
            for member in source:
                member_parts = Path(member.name).parts
                if not member.isfile() or len(member_parts) < 2:
                    continue
                inner = _chromium_path(member_parts) if chromium else None
                if inner is not None:
                    keep = chromium_notice(inner, wanted, covered)
                else:
                    keep = _named_notice(member_parts)
                if not keep:
                    continue
                stream = source.extractfile(member)
                if stream is None:
                    raise RuntimeError(f"Unreadable source notice: {member.name}")
                content = stream.read().decode("utf-8", errors="replace")
                parts.extend([f"\n--- {archive.name}: {member.name} ---\n", content, "\n"])
    return "".join(parts)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=ROOT / ".scratch/library-sources")
    args = parser.parse_args()
    cache = args.cache.resolve()
    cache.mkdir(parents=True, exist_ok=True)
    manifest = ROOT / "packaging/third-party-sources.json"
    records = json.loads(manifest.read_text(encoding="utf-8"))
    archives = []
    for record in records:
        name = record["file"]
        if Path(name).name != name:
            raise RuntimeError("Source manifest filenames must be plain filenames")
        path = cache / name
        if not path.exists():
            if not record["url"].startswith("https://"):
                raise RuntimeError("Source downloads require HTTPS")
            temporary = path.with_suffix(path.suffix + ".part")
            with urllib.request.urlopen(record["url"], timeout=60) as response:  # noqa: S310
                with temporary.open("wb") as target:
                    while chunk := response.read(1024 * 1024):
                        target.write(chunk)
            if digest(temporary) != record["sha256"]:
                raise RuntimeError(f"Source hash mismatch: {name}")
            temporary.replace(path)
        if digest(path) != record["sha256"]:
            raise RuntimeError(f"Cached source hash mismatch: {name}")
        archives.append(path)
        print(f"Verified {name}", flush=True)
    materials = ROOT / "build/source-materials"
    materials.mkdir(parents=True, exist_ok=True)
    notice = materials / "qt-third-party-notices.txt"
    notice.write_text(notices(archives), encoding="utf-8")
    (materials / "source-notices.json").write_text(
        json.dumps({"manifest_sha256": digest(manifest), "notices_sha256": digest(notice)}) + "\n",
        encoding="utf-8",
    )
    destination = ROOT / "dist/release"
    destination.mkdir(parents=True, exist_ok=True)
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "version"
    ]
    bundle = destination / f"audio-transcriber-{version}-library-sources.zip"
    with zipfile.ZipFile(bundle, "w", compression=zipfile.ZIP_STORED) as output:
        for archive in archives:
            output.write(archive, "upstream/" + archive.name)
        output.write(manifest, manifest.name)
        output.write(ROOT / "packaging/LIBRARY_BUILD.md", "LIBRARY_BUILD.md")
        output.write(notice, notice.name)
        output.write(ROOT / "packaging/build_ffmpeg.sh", "build_ffmpeg.sh")
        output.write(ROOT / "packaging/prepare_ffmpeg.py", "prepare_ffmpeg.py")
    print(f"Created {bundle.name}: {bundle.stat().st_size} bytes")


if __name__ == "__main__":
    main()
