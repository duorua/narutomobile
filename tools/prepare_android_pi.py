#!/usr/bin/env python3
"""把仓库里的 assets + agent 合成 MaaFwApp 能 sync 的一份 PI 根。

interface.json 在 assets/，agent 在仓库根。Gradle 的 include 只能相对 assets 目录，
所以先摊到 Android/pi-root/：根上是 interface.json，旁边是 agent/。
"""

from __future__ import annotations

import hashlib
import shutil
import sys
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory

REPO = Path(__file__).resolve().parents[1]
DEST = REPO / "Android" / "pi-root"
OCR_PATH = Path("resource/base/model/ocr")
IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", ".git")
NCNN_MODEL_URL = (
    "https://raw.githubusercontent.com/MaaXYZ/MaaCommonAssets/"
    "6410ab261bda8421d772405d9057661808b02c09/OCR/ppocr_v6/small-ncnn"
)
NCNN_MODEL_HASHES = {
    "det.ncnn.param": "9016c47f7a26df0a8d1e3a01aa3ccb5a0bbebcf965bd2229006e413d7245ef95",
    "det.ncnn.bin": "7501bbf57123b028580b1d17ebe2af3e1bb06eac4f852e768013bbf29c225095",
    "rec.ncnn.param": "b4574bf53cf22f5efc2515f0b828d75d04471b15939e8217507743fc4ab70e55",
    "rec.ncnn.bin": "45f561faa4e41cac1161e789f583f403e1a8bc6455d46368ff771e09ae204b30",
    "keys.txt": "b5f2bfe2bdd9448429e3e82b51c789775d9b42f2403d082b00662eb77e401c5d",
}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as model:
        for chunk in iter(lambda: model.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def prepare_ncnn_ocr(target: Path, previous: Path) -> None:
    for name, expected in NCNN_MODEL_HASHES.items():
        cached = previous / name
        destination = target / name
        if cached.is_file() and sha256(cached) == expected:
            shutil.copyfile(cached, destination)
        else:
            url = f"{NCNN_MODEL_URL}/{name}"
            print(f"Downloading NCNN OCR file: {url}", flush=True)
            try:
                with urllib.request.urlopen(url, timeout=60) as source, destination.open("wb") as model:
                    shutil.copyfileobj(source, model)
            except OSError as error:
                raise RuntimeError(f"Failed to download NCNN OCR file {name}: {error}") from error
        if sha256(destination) != expected:
            raise ValueError(f"NCNN OCR file {name} failed SHA-256 verification")


def prepare_pi_tree(assets: Path, staging: Path) -> None:
    ocr_parent = assets / OCR_PATH.parent

    def ignore_project_ocr(directory: str, names: list[str]) -> set[str]:
        ignored = IGNORE(directory, names)
        if Path(directory) == ocr_parent:
            ignored.add(OCR_PATH.name)
        return ignored

    for child in assets.iterdir():
        if child.name == "android":
            continue
        target = staging / child.name
        if child.is_dir():
            shutil.copytree(child, target, ignore=ignore_project_ocr)
        else:
            shutil.copy2(child, target)

    ocr_dir = staging / OCR_PATH
    ocr_dir.mkdir(parents=True)
    prepare_ncnn_ocr(ocr_dir, DEST / OCR_PATH)

    shutil.copy2(assets / "android" / "interface.json", staging / "interface.json")
    shutil.copytree(REPO / "agent", staging / "agent", ignore=IGNORE)

    for name in ("LICENSE", "CONTACT", "DISCLAIMER.md"):
        src = REPO / name
        if src.is_file():
            shutil.copy2(src, staging / name)

    logo_ico = REPO / "docs" / "imgs" / "logo.ico"
    if logo_ico.is_file():
        shutil.copy2(logo_ico, staging / "resource" / "logo.ico")

    logo_png = REPO / "docs" / "imgs" / "logo.png"
    if logo_png.is_file():
        dest_logo = staging / "docs" / "imgs"
        dest_logo.mkdir(parents=True, exist_ok=True)
        shutil.copy2(logo_png, dest_logo / "logo.png")


def main() -> int:
    assets = REPO / "assets"
    android_interface = assets / "android" / "interface.json"
    if not android_interface.is_file():
        print(f"missing {android_interface}", file=sys.stderr)
        return 1

    with TemporaryDirectory(dir=DEST.parent) as directory:
        staging = Path(directory) / DEST.name
        staging.mkdir()
        prepare_pi_tree(assets, staging)
        if DEST.exists():
            shutil.rmtree(DEST)
        staging.rename(DEST)

    files = sum(1 for path in DEST.rglob("*") if path.is_file())
    print(f"{files} files -> {DEST} (OCR: ncnn)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
