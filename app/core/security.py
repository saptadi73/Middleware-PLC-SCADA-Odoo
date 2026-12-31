"""API key guard untuk endpoint yang mengubah data atau membuka log."""
import secrets

from fastapi import Header, HTTPException, Request

from app.core.config import get_settings

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def require_api_key(x_api_key: str | None = Header(default=None)) -> None:
    """Tolak request tanpa X-API-Key yang benar (fail closed bila belum dikonfigurasi)."""
    expected = get_settings().middleware_api_key
    if not expected:
        raise HTTPException(
            status_code=503,
            detail="MIDDLEWARE_API_KEY belum diatur di .env middleware",
        )
    if not x_api_key or not secrets.compare_digest(
        x_api_key.encode("utf-8"), expected.encode("utf-8")
    ):
        raise HTTPException(status_code=401, detail="X-API-Key tidak valid")


def require_api_key_for_writes(
    request: Request, x_api_key: str | None = Header(default=None)
) -> None:
    """Endpoint baca tetap terbuka untuk kiosk; semua perubahan wajib API key."""
    if request.method not in SAFE_METHODS:
        require_api_key(x_api_key)
