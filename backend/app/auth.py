"""Login: one password, stored as a scrypt hash, and a signed session cookie.

Standard library only. The password itself is never stored or logged; the
hash and the session secret live in ``.env`` (written by
``python -m backend.scripts.set_password``). Without both, nobody can log in.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import os
from collections import deque

COOKIE = "tp_session"
# Set on a successful login and sent only to POST /api/login: "this browser has logged in before".
# It opens nothing; it only lets that browser's login pass the global net (Throttle).
DEVICE_COOKIE = "tp_device"
DEVICE_DAYS = 90

_SCHEME = "scrypt"
# New hashes (2026-12-17 audit): OWASP's N=2**14, r=8, p=5 (p=1 before). More parallelism, not more memory: it
# stays inside the standard library's default 32 MiB, so a server still running older code can check it too.
_N, _R, _P = 2**14, 8, 5
_KEY_BYTES = 32
# A stored hash asking for more than these is refused, not computed (scrypt's time grows with n * r * p).
_MAX_SCRYPT_N, _MAX_SCRYPT_R, _MAX_SCRYPT_P = 2**17, 16, 8
MAX_PASSWORD_BYTES = 1024  # refuse absurd inputs before hashing them


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def hash_password(password: str, salt: bytes | None = None) -> str:
    """``scrypt$n$r$p$salt$key``, safe to keep in ``.env``."""
    secret = password.encode("utf-8")
    if not secret or len(secret) > MAX_PASSWORD_BYTES:
        raise ValueError("the password must be 1 to 1024 bytes long")
    salt = salt if salt is not None else os.urandom(16)
    key = hashlib.scrypt(secret, salt=salt, n=_N, r=_R, p=_P, dklen=_KEY_BYTES, maxmem=_maxmem(_N, _R))
    return f"{_SCHEME}${_N}${_R}${_P}${_b64(salt)}${_b64(key)}"


def verify_password(password: str, stored: str) -> bool:
    """Whether ``password`` matches the stored hash. Never raises on bad input."""
    try:
        scheme, n, r, p, salt, key = stored.split("$")
        secret = password.encode("utf-8")
        if scheme != _SCHEME or not secret or len(secret) > MAX_PASSWORD_BYTES:
            return False
        expected = _unb64(key)
        if len(expected) != _KEY_BYTES:  # a cut-off hash must match nothing
            return False
        cost, block, par = int(n), int(r), int(p)
        if not (2 <= cost <= _MAX_SCRYPT_N and 1 <= block <= _MAX_SCRYPT_R and 1 <= par <= _MAX_SCRYPT_P):
            return False
        actual = hashlib.scrypt(
            secret, salt=_unb64(salt), n=cost, r=block, p=par, dklen=len(expected), maxmem=_maxmem(cost, block)
        )
    except (ValueError, TypeError, MemoryError):
        return False
    return hmac.compare_digest(actual, expected)


def _maxmem(n: int, r: int) -> int:
    """Room for scrypt's memory (128 * r * n bytes) plus a margin: the standard library's default is 32 MiB."""
    return 128 * r * n + 2**24


def _sign(secret: str, expires: int, purpose: str = "session") -> str:
    return hmac.new(secret.encode("utf-8"), f"{purpose}:{expires}".encode("ascii"), hashlib.sha256).hexdigest()


def new_token(secret: str, now: float, hours: float) -> str:
    """A session token ``<expiry>.<signature>`` valid for ``hours``."""
    if not secret:
        raise ValueError("no session secret is set")
    expires = int(now + hours * 3600)
    return f"{expires}.{_sign(secret, expires)}"


def token_valid(token: str | None, secret: str, now: float) -> bool:
    return _valid(token, secret, now, "session")


def _valid(token: str | None, secret: str, now: float, purpose: str) -> bool:
    if not token or not secret:
        return False
    try:
        raw, signature = token.split(".")
        expires = int(raw)
    except ValueError:
        return False
    # One spelling per token: int() also reads "0123", "+123", "1_23" and other scripts' digits, and a copy
    # written so would pass the signature but not the list of tokens ended by "log out" (2026-12-17 audit).
    if raw != str(expires) or expires <= 0:
        return False
    # Compared as bytes: a cookie may carry any characters.
    matches = hmac.compare_digest(signature.encode("utf-8"), _sign(secret, expires, purpose).encode("ascii"))
    return matches and now < expires


def new_device_token(secret: str, now: float, days: float = DEVICE_DAYS) -> str:
    """A token ``<expiry>.<signature>`` that marks a browser that logged in. Signed for another purpose
    than a session token, so neither can stand in for the other."""
    if not secret:
        raise ValueError("no session secret is set")
    expires = int(now + days * 86400)
    return f"{expires}.{_sign(secret, expires, 'device')}"


def device_token_valid(token: str | None, secret: str, now: float) -> bool:
    return _valid(token, secret, now, "device")


class Throttle:
    """Slows down password guessing, per client address, with a global safety net.

    Per address: after ``FREE_TRIES`` wrong tries from one address, a pause that
    doubles with each further wrong try (``FIRST_PAUSE`` up to ``MAX_PAUSE``).
    A right password clears that address only.

    Why per address although the site has a single account: the target is the
    one password, and an address is easy to change, so an earlier version
    counted globally. But a global count lets anyone on the internet keep the
    owner locked out with one wrong try per pause, and the site is public now
    (Tailscale Funnel). So each address has its own pause, and one address
    can never lock another out. IPv6 addresses count per /64 network (one
    subscriber's block), so an attacker cannot step through the addresses of
    their own block for fresh tries.

    Global net, against guessing from many addresses: when more than
    ``GLOBAL_FREE`` wrong tries came in the last ``GLOBAL_WINDOW`` seconds (from
    all addresses together), every address waits ``GLOBAL_SPACING`` seconds
    after the last wrong try before its next check. This slows mass guessing
    to at most one password every ``GLOBAL_SPACING`` seconds. One address alone
    cannot switch the net on: its own pauses allow it at most 9 wrong tries
    in ``GLOBAL_WINDOW``.

    The net is one shared slot: a guesser with many addresses who sends a
    wrong try each time the spacing ends keeps it busy, and a try from anyone
    else then lands inside the spacing and is refused, for as long as that
    goes on. So a browser that has logged in before (it carries a valid
    ``DEVICE_COOKIE``, which only a right password gets) is not held by the
    net (``trusted``): the owner's own browser always gets its check, under
    its own address's pause only. A browser that never logged in (a new
    phone, cleared cookies) still waits for the net while such an attack runs.

    Which address a request comes from is decided by the caller (main.py:
    the peer, or behind the local proxy the last X-Forwarded-For entry).
    Kept in memory: a restart forgets the counts.
    """

    FREE_TRIES = 5
    FIRST_PAUSE = 30.0
    MAX_PAUSE = 900.0
    GLOBAL_WINDOW = 900.0
    GLOBAL_FREE = 30
    GLOBAL_SPACING = 3.0
    MAX_ADDRESSES = 10_000  # addresses remembered at most; the oldest unlocked ones are forgotten first

    def __init__(self) -> None:
        self._addresses: dict[str, tuple[int, float, float]] = {}  # key -> (failures, locked until, last failure)
        self._recent: deque[float] = deque()  # times of wrong tries in the last GLOBAL_WINDOW, all addresses

    @staticmethod
    def key(address: str) -> str:
        """The address an attempt is counted under: the address itself, an IPv6 one as its /64."""
        try:
            parsed = ipaddress.ip_address(address)
        except ValueError:
            return address
        if isinstance(parsed, ipaddress.IPv6Address):
            if parsed.ipv4_mapped is not None:
                return str(parsed.ipv4_mapped)
            return str(ipaddress.ip_network(f"{parsed}/64", strict=False))
        return str(parsed)

    def _prune(self, now: float) -> None:
        while self._recent and self._recent[0] <= now - self.GLOBAL_WINDOW:
            self._recent.popleft()

    def wait(self, now: float, address: str = "", trusted: bool = False) -> float:
        """Seconds until the next try from ``address`` is allowed (0 when allowed now).

        ``trusted``: the browser has logged in before (a valid device token); the global net does not
        hold it, its address's own pause still does."""
        self._prune(now)
        entry = self._addresses.get(self.key(address))
        own = max(0.0, entry[1] - now) if entry else 0.0
        net = 0.0
        if not trusted and len(self._recent) > self.GLOBAL_FREE:
            net = max(0.0, self._recent[-1] + self.GLOBAL_SPACING - now)
        return max(own, net)

    def failed(self, now: float, address: str = "") -> None:
        key = self.key(address)
        failures, locked, _ = self._addresses.pop(key, (0, 0.0, 0.0))
        failures += 1
        over = failures - self.FREE_TRIES
        if over >= 0:
            locked = now + min(self.FIRST_PAUSE * 2 ** min(over, 16), self.MAX_PAUSE)
        self._addresses[key] = (failures, locked, now)  # re-inserted: the dict keeps the newest last
        self._recent.append(now)
        self._prune(now)
        if len(self._addresses) > self.MAX_ADDRESSES:
            # Forget the oldest addresses that are not paused; if all are, the oldest.
            for old in [k for k, (_, until, _) in self._addresses.items() if until <= now][: len(self._addresses) - self.MAX_ADDRESSES]:
                del self._addresses[old]
            while len(self._addresses) > self.MAX_ADDRESSES:
                del self._addresses[next(iter(self._addresses))]

    def succeeded(self, address: str = "") -> None:
        self._addresses.pop(self.key(address), None)
