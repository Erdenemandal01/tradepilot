"""Give the site a new session secret, nothing else.

    python -m backend.scripts.rotate_session_secret            (the .env in this folder)
    python -m backend.scripts.rotate_session_secret --env path/to/.env

For the owner, after the .env was shared (in an archive, for example): every
session cookie made with the old secret stops working once the server is
restarted, so a copied cookie or a cookie forged with the old secret is
useless. The script rewrites only the TRADEPILOT_SESSION_SECRET line with a
new random value (``secrets.token_urlsafe(48)``, as set_password writes).
Every other line stays byte for byte as it was: the same text, the same line
endings, the same order. When there is no such line, one is added at the
end. The new value is never printed. The file is written beside itself and
moved into place, so a failed write leaves the old file whole.

The secret only signs session cookies. It does not change the password: if
the .env was shared, run set_password as well (a new password; it also
writes a new session secret) and replace every other key that was in the
file (SMTP password, Twelve Data key) at its provider.
"""

from __future__ import annotations

import argparse
import os
import re
import secrets
import sys
from pathlib import Path

KEY = "TRADEPILOT_SESSION_SECRET"
# A KEY=... line: optional UTF-8 byte order mark (first line), spaces, "export ", the key, "=".
LINE = re.compile(rb"^(\xef\xbb\xbf)?([ \t]*(?:export[ \t]+)?" + KEY.encode() + rb"[ \t]*=)(.*?)(\r\n|\n|\r)?$", re.S)


def new_secret() -> str:
    return secrets.token_urlsafe(48)


def rotate(data: bytes, secret: str) -> tuple[bytes, int]:
    """``data`` with the value of every KEY line replaced by ``secret``; the count of lines replaced.

    No such line: one is added at the end (after a line break, when the last line had none).
    """
    lines = data.splitlines(keepends=True)
    out: list[bytes] = []
    replaced = 0
    for line in lines:
        match = LINE.match(line)
        if match is None:
            out.append(line)
            continue
        bom, head, _value, end = match.groups()
        out.append((bom or b"") + head + secret.encode("ascii") + (end or b""))
        replaced += 1
    if replaced:
        return b"".join(out), replaced
    ending = b"\r\n" if b"\r\n" in data else b"\n"
    tail = b"" if not data or data.endswith((b"\n", b"\r")) else ending
    return data + tail + f"{KEY}={secret}".encode("ascii") + ending, 0


def write_beside(path: Path, data: bytes) -> None:
    """Write ``data`` to ``path`` through a draft beside it (mode 0600 where the system has modes)."""
    draft = path.with_name(path.name + ".new")
    handle = os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(handle, "wb") as file:
        file.write(data)
    if os.name == "posix":
        os.chmod(draft, 0o600)
    try:
        os.replace(draft, path)
    except OSError:
        draft.unlink(missing_ok=True)
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Replace only TRADEPILOT_SESSION_SECRET in a .env file")
    parser.add_argument("--env", default=".env", help="path of the .env file (default: .env)")
    args = parser.parse_args(argv)
    path = Path(args.env)
    if not path.is_file():
        print(f"No file at {path}. Nothing was changed.", file=sys.stderr)
        return 1
    data, replaced = rotate(path.read_bytes(), new_secret())
    write_beside(path, data)
    if replaced:
        print(f"{KEY} in {path} has a new value ({replaced} line(s) replaced; every other line unchanged).")
    else:
        print(f"{path} had no {KEY} line: one was added at the end.")
    print("The value is not shown. Restart the server: every open browser then has to log in again.")
    print("If the .env was shared, also run: python -m backend.scripts.set_password (a new password),")
    print("and replace the other keys that were in it (SMTP password, Twelve Data key) at their providers.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
