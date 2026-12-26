from __future__ import annotations

import base64
import hashlib
import hmac
import io
import secrets
import struct
import time
from urllib.parse import quote

import qrcode
import qrcode.image.svg


def generate_totp_secret(num_bytes: int = 20) -> str:
    """Generate a base32-encoded RFC 6238 TOTP secret (160-bit)."""
    return base64.b32encode(secrets.token_bytes(num_bytes)).decode("ascii").rstrip("=")


def _normalize_b32(secret: str) -> bytes:
    cleaned = secret.strip().replace(" ", "").upper()
    pad_len = (-len(cleaned)) % 8
    return base64.b32decode(cleaned + ("=" * pad_len))


def compute_totp(secret: str, for_time: int | None = None, step: int = 30, digits: int = 6) -> str:
    """Compute a 6-digit RFC 6238 SHA-1 TOTP code."""
    t = int(time.time()) if for_time is None else int(for_time)
    counter = t // step
    key = _normalize_b32(secret)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(code_int % (10**digits)).zfill(digits)


def verify_totp(secret: str, code: str, window: int = 1, step: int = 30) -> bool:
    """Constant-time RFC 6238 verification with ±window step clock-skew tolerance."""
    cleaned = re_digits(code)
    if len(cleaned) != 6:
        return False
    now = int(time.time())
    matched = False
    for offset in range(-window, window + 1):
        expected = compute_totp(secret, for_time=now + (offset * step), step=step)
        if hmac.compare_digest(cleaned, expected):
            matched = True
    return matched


def re_digits(val: str) -> str:
    return "".join(ch for ch in str(val or "") if ch.isdigit())


def build_otpauth_uri(secret: str, username: str, issuer: str = "AI Trading Fund") -> str:
    label = quote(f"{issuer}:{username}")
    return f"otpauth://totp/{label}?secret={secret}&issuer={quote(issuer)}&algorithm=SHA1&digits=6&period=30"


def generate_qr_data_url(otpauth_uri: str) -> str:
    """Generate a self-contained SVG data URL for scanning in Google Authenticator / Authy."""
    img = qrcode.make(otpauth_uri, image_factory=qrcode.image.svg.SvgPathImage)
    buf = io.BytesIO()
    img.save(buf)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/svg+xml;base64,{b64}"


def generate_recovery_codes(count: int = 8) -> tuple[list[str], list[str]]:
    """Return (plaintext_codes, sha256_hashes). Plaintext is shown once; only hashes are stored."""
    plain: list[str] = []
    hashes: list[str] = []
    for _ in range(count):
        raw = f"{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}"
        plain.append(raw)
        hashes.append(hash_recovery_code(raw))
    return plain, hashes


def hash_recovery_code(code: str) -> str:
    normalized = code.strip().upper().replace(" ", "")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()
