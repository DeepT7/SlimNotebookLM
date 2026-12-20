"""On-demand, cached Office-to-PDF conversion via headless LibreOffice."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

OFFICE_EXTENSIONS = {
    ".docx", ".doc", ".pptx", ".ppt", ".xlsx", ".xls",
    ".odt", ".odp", ".ods", ".rtf",
}

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PDF_CACHE_DIR = PROJECT_ROOT / "output" / "pdf_cache"

_LOCKS_GUARD = threading.Lock()
_KEY_LOCKS: dict[str, threading.Lock] = {}


class OfficeConversionError(RuntimeError):
    """Raised when an Office document cannot be converted to PDF."""


def is_office_file(path: Path) -> bool:
    return path.suffix.lower() in OFFICE_EXTENSIONS


def find_libreoffice() -> str | None:
    """Return the path to the LibreOffice binary if installed."""
    env_bin = os.environ.get("LIBREOFFICE_BIN", "").strip()
    if env_bin and Path(env_bin).is_file() and os.access(env_bin, os.X_OK):
        return env_bin
    for name in ("soffice", "libreoffice"):
        found = shutil.which(name)
        if found:
            return found
    return None


def can_convert_office() -> bool:
    return find_libreoffice() is not None


def _get_key_lock(cache_key: str) -> threading.Lock:
    with _LOCKS_GUARD:
        lock = _KEY_LOCKS.get(cache_key)
        if lock is None:
            lock = threading.Lock()
            _KEY_LOCKS[cache_key] = lock
        return lock


def _cache_key(target: Path) -> str:
    stat = target.stat()
    raw = f"{target.resolve()}:{stat.st_size}:{stat.st_mtime_ns}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def convert_to_pdf(target: Path, *, timeout: int = 60) -> Path:
    """Convert an Office file to PDF using headless LibreOffice with disk caching."""
    if not is_office_file(target):
        raise OfficeConversionError(f"unsupported Office extension: {target.suffix}")

    soffice = find_libreoffice()
    if not soffice:
        raise OfficeConversionError(
            "LibreOffice (soffice) is not installed on the server"
        )

    key = _cache_key(target)
    cached_pdf = PDF_CACHE_DIR / f"{key}.pdf"
    if cached_pdf.is_file() and cached_pdf.stat().st_size > 0:
        return cached_pdf

    lock = _get_key_lock(key)
    with lock:
        if cached_pdf.is_file() and cached_pdf.stat().st_size > 0:
            return cached_pdf

        PDF_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="office_pdf_") as tmp:
            tmp_dir = Path(tmp)
            profile_dir = tmp_dir / "profile"
            out_dir = tmp_dir / "out"
            profile_dir.mkdir()
            out_dir.mkdir()

            cmd = [
                soffice,
                "--headless",
                "--nologo",
                "--nodefault",
                "--nofirststartwizard",
                f"-env:UserInstallation={profile_dir.as_uri()}",
                "--convert-to",
                "pdf",
                "--outdir",
                str(out_dir),
                str(target),
            ]
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise OfficeConversionError(
                    f"LibreOffice timed out after {timeout}s converting {target.name}"
                ) from exc
            except OSError as exc:
                raise OfficeConversionError(f"failed to run LibreOffice: {exc}") from exc

            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout or "").strip() or f"exit {proc.returncode}"
                raise OfficeConversionError(f"LibreOffice conversion failed: {detail}")

            produced = sorted(out_dir.glob("*.pdf"))
            if not produced or produced[0].stat().st_size == 0:
                raise OfficeConversionError(
                    f"LibreOffice did not produce a PDF for {target.name}"
                )

            tmp_dest = PDF_CACHE_DIR / f".{key}.{os.getpid()}.tmp"
            shutil.copyfile(produced[0], tmp_dest)
            os.replace(tmp_dest, cached_pdf)

    return cached_pdf
