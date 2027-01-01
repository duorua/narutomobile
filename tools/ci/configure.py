import urllib.request
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

from utils import assets_dir

OCR_DOWNLOAD_URL = "https://download.maafw.xyz/MaaCommonAssets/OCR/ppocr_v6/ppocr_v6-small.zip"
OCR_FILES = ("det.onnx", "rec.onnx", "keys.txt")


def _missing_files(directory: Path) -> list[str]:
    missing = []
    for name in OCR_FILES:
        path = directory / name
        if not path.is_file() or path.stat().st_size == 0:
            missing.append(name)
    return missing


def configure_ocr_model():
    ocr_dir = assets_dir / "resource" / "base" / "model" / "ocr"
    missing = _missing_files(ocr_dir)
    if not missing:
        print("Found existing OCR model, skipping download.")
        return

    print(f"Downloading OCR model from {OCR_DOWNLOAD_URL}...")
    ocr_dir.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=ocr_dir.parent) as tmp:
        zip_path = Path(tmp) / "ocr.zip"
        urllib.request.urlretrieve(OCR_DOWNLOAD_URL, zip_path)

        print("Extracting OCR model...")
        staged = Path(tmp) / "ocr"
        with zipfile.ZipFile(zip_path) as zip_ref:
            zip_ref.extractall(staged)

        if incomplete := _missing_files(staged):
            raise ValueError(f"Missing or empty OCR files: {', '.join(incomplete)}")

        if not ocr_dir.exists():
            staged.rename(ocr_dir)
        else:
            # Repair incomplete installs without overwriting existing non-empty models.
            for name in missing:
                (staged / name).replace(ocr_dir / name)

    print("OCR model configured successfully.")


if __name__ == "__main__":
    configure_ocr_model()
    print("OCR model configured.")
