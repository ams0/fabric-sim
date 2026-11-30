"""Shared helpers: auth, deterministic MAC/serial generation."""

from __future__ import annotations

import base64
import hashlib
import secrets

from fastapi import HTTPException, Request


def mac_for(*parts: str) -> str:
    """Deterministic, locally-administered unicast MAC derived from names."""
    h = hashlib.sha256("/".join(parts).encode()).digest()
    octets = [0x02, h[0], h[1], h[2], h[3], h[4]]
    return ":".join(f"{o:02x}" for o in octets)


def serial_for(*parts: str, prefix: str = "SIM") -> str:
    h = hashlib.sha256("/".join(parts).encode()).hexdigest().upper()
    return f"{prefix}{h[:10]}"


def uuid_for(*parts: str) -> str:
    h = hashlib.sha256("/".join(parts).encode()).hexdigest()
    return f"{h[0:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"


def make_basic_auth(username: str, password: str, enabled: bool = True, realm: str = "device"):
    """FastAPI dependency enforcing HTTP Basic auth with fixed credentials."""

    async def check(request: Request) -> str:
        if not enabled:
            return username
        header = request.headers.get("authorization", "")
        if header.lower().startswith("basic "):
            try:
                user, _, pw = base64.b64decode(header[6:]).decode().partition(":")
            except Exception:  # noqa: BLE001
                user, pw = "", ""
            if secrets.compare_digest(user, username) and secrets.compare_digest(pw, password):
                return user
        raise HTTPException(
            status_code=401,
            detail="authentication required",
            headers={"WWW-Authenticate": f'Basic realm="{realm}"'},
        )

    return check
