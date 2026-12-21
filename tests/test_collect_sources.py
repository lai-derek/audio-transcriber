"""Chromium's notices in the Qt WebEngine source archive come from README.chromium."""

from __future__ import annotations

import importlib.util
import io
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "collect_sources", ROOT / "packaging/collect_sources.py"
)
assert spec is not None and spec.loader is not None
collect_sources = importlib.util.module_from_spec(spec)
spec.loader.exec_module(collect_sources)

TOP = "qtwebengine-everywhere-src-6.140.0"
CHROMIUM = f"{TOP}/src/3rdparty/chromium"


def _archive(tmp_path: Path, name: str, files: dict[str, str]) -> Path:
    path = tmp_path / name
    with tarfile.open(path, "w:xz") as archive:
        for member, text in files.items():
            data = text.encode("utf-8")
            info = tarfile.TarInfo(member)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return path


def test_chromium_notices_follow_readme_chromium(tmp_path):
    webengine = _archive(
        tmp_path,
        f"{TOP}.tar.xz",
        {
            # Qt's own part keeps the file-name rule.
            f"{TOP}/LICENSES/LGPL-3.0-only.txt": "QT-LGPL3",
            f"{TOP}/src/core/qt_attribution.json": "QT-ATTRIBUTION",
            # Listed in README.chromium, whatever the file is called.
            f"{CHROMIUM}/third_party/ffmpeg/README.chromium": (
                "Name: FFmpeg\nURL: https://ffmpeg.org\nLicense File: CREDITS.chromium\n"
                "Shipped: yes\nDescription:\nNote: several licenses.\n"
            ),
            f"{CHROMIUM}/third_party/ffmpeg/CREDITS.chromium": "FFMPEG-CREDITS",
            f"{CHROMIUM}/third_party/ffmpeg/LICENSE.md": "FFMPEG-UNLISTED",
            # Two files, one named from the source root.
            f"{CHROMIUM}/third_party/zlib/README.chromium": (
                "Name: zlib\nLicense File: LICENSE, //third_party/zlib/contrib/NOTICE\n"
            ),
            f"{CHROMIUM}/third_party/zlib/LICENSE": "ZLIB-LICENSE",
            f"{CHROMIUM}/third_party/zlib/contrib/NOTICE": "ZLIB-CONTRIB",
            # Not shipped: left out.
            f"{CHROMIUM}/third_party/catapult/README.chromium": (
                "Name: Catapult\nLicense File: LICENSE\nShipped: no\n"
            ),
            f"{CHROMIUM}/third_party/catapult/LICENSE": "CATAPULT",
            # A README naming no file: the name rule still applies there.
            f"{CHROMIUM}/third_party/tiny/README.chromium": "Name: Tiny\n",
            f"{CHROMIUM}/third_party/tiny/COPYING": "TINY-COPYING",
            # No README: the name rule, but not in tests, tools or docs.
            f"{CHROMIUM}/LICENSE": "CHROMIUM-BSD",
            f"{CHROMIUM}/tools/perf/LICENSE": "TOOL-LICENSE",
            f"{CHROMIUM}/base/test/data/LICENSE": "TEST-LICENSE",
            f"{CHROMIUM}/base/strings/string_util.cc": "CODE",
        },
    )
    other = _archive(
        tmp_path,
        "qtbase-everywhere-src-6.12.1.tar.xz",
        {"qtbase-everywhere-src-6.12.1/LICENSES/LGPL-3.0-only.txt": "QTBASE-LGPL3"},
    )
    text = collect_sources.notices([webengine, other])
    for kept in (
        "QT-LGPL3",
        "QT-ATTRIBUTION",
        "FFMPEG-CREDITS",
        "ZLIB-LICENSE",
        "ZLIB-CONTRIB",
        "TINY-COPYING",
        "CHROMIUM-BSD",
        "QTBASE-LGPL3",
    ):
        assert kept in text
    for dropped in ("FFMPEG-UNLISTED", "CATAPULT", "TOOL-LICENSE", "TEST-LICENSE", "CODE"):
        assert dropped not in text
    assert text.count("ZLIB-LICENSE") == 1


def test_readme_license_files_are_read_relative_to_their_folder():
    folder = ("third_party", "x")
    assert collect_sources.readme_license_files(folder, "License File: LICENSE\n") == [
        ("third_party", "x", "LICENSE")
    ]
    assert collect_sources.readme_license_files(folder, "License File: /LICENSE\n") == [
        ("LICENSE",)
    ]
    assert collect_sources.readme_license_files(folder, "License File: ../../etc/passwd\n") == []
    assert collect_sources.readme_license_files(folder, "License File: NOT_SHIPPED\n") == []
    assert collect_sources.readme_license_files(folder, "Shipped: no\nLicense File: A\n") is None
