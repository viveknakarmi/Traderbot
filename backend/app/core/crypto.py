from __future__ import annotations

import base64
import hashlib
import os

from Crypto.Cipher import AES


def _derive_32_byte_key(raw_secret: str) -> bytes:
    """Derive a fixed 32-byte AES-256 key from ENCRYPTION_KEY."""
    return hashlib.sha256(raw_secret.encode("utf-8")).digest()


def encrypt_secret(plaintext: str, encryption_key: str) -> str:
    """
    Encrypt plaintext using AES-256-GCM with a fresh 12-byte random IV per write.
    Returns base64-encoded payload: iv (12B) + tag (16B) + ciphertext.
    """
    if not plaintext:
        raise ValueError("Cannot encrypt empty secret.")
    key = _derive_32_byte_key(encryption_key)
    iv = os.urandom(12)
    cipher = AES.new(key, AES.MODE_GCM, nonce=iv)
    ciphertext, tag = cipher.encrypt_and_digest(plaintext.encode("utf-8"))
    return base64.b64encode(iv + tag + ciphertext).decode("ascii")


def decrypt_secret(encoded_payload: str, encryption_key: str) -> str:
    """Decrypt an AES-256-GCM payload produced by encrypt_secret."""
    raw = base64.b64decode(encoded_payload.encode("ascii"))
    if len(raw) < 29:
        raise ValueError("Invalid encrypted secret payload.")
    iv = raw[:12]
    tag = raw[12:28]
    ciphertext = raw[28:]
    key = _derive_32_byte_key(encryption_key)
    cipher = AES.new(key, AES.MODE_GCM, nonce=iv)
    return cipher.decrypt_and_verify(ciphertext, tag).decode("utf-8")
