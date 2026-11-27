import shutil
import subprocess
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import Path

from atlas.config import HARVEST_ALLOWED_EXTS, MAX_ARCHIVE_INSPECT_BYTES


def find_7z_executable() -> str | None:
    for candidate in ["7z", r"C:\Program Files\7-Zip\7z.exe", r"C:\Program Files (x86)\7-Zip\7z.exe"]:
        found = shutil.which(candidate) if candidate == "7z" else (candidate if Path(candidate).exists() else None)
        if found:
            return found
    return None


@contextmanager
def extract_archive_docs_temp(arch_path: Path, seven_zip: str | None):
    """Распаковывает только текстовые документы во временную папку и удаляет её после выхода."""
    try:
        if arch_path.stat().st_size > MAX_ARCHIVE_INSPECT_BYTES:
            yield []
            return
    except OSError:
        yield []
        return

    ext = arch_path.suffix.lower()
    with tempfile.TemporaryDirectory(prefix="atlas_arch_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        ok = False

        if ext == ".zip":
            try:
                with zipfile.ZipFile(arch_path, "r") as zf:
                    for info in zf.infolist():
                        if info.is_dir() or ".." in Path(info.filename).parts:
                            continue
                        if Path(info.filename).suffix.lower() in HARVEST_ALLOWED_EXTS:
                            zf.extract(info, tmp_path)
                ok = True
            except Exception:
                ok = False
        elif ext in {".rar", ".7z"} and seven_zip:
            try:
                masks = [f"*{e}" for e in HARVEST_ALLOWED_EXTS]
                res = subprocess.run(
                    [seven_zip, "x", "-y", f"-o{tmp_path}", str(arch_path), *masks, "-r"],
                    capture_output=True,
                    text=True,
                    timeout=120,
                    check=False,
                )
                ok = res.returncode == 0
            except Exception:
                ok = False

        if not ok:
            yield []
            return

        extracted = [
            (p, f"{arch_path} :: {p.relative_to(tmp_path)}")
            for p in tmp_path.rglob("*")
            if p.is_file() and p.suffix.lower() in HARVEST_ALLOWED_EXTS
        ]
        yield extracted
