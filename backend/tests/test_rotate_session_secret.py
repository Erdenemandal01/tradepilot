"""The owner's script that gives the site a new session secret and leaves every other .env line alone.

Every test works on a temporary file; the project's own .env is never opened.
"""

from __future__ import annotations

import os

import pytest

from backend.app import auth
from backend.app.config import Settings
from backend.scripts import rotate_session_secret as rs

KEY = "TRADEPILOT_SESSION_SECRET"
OLD = "old-secret-that-was-in-the-archive"


@pytest.fixture(autouse=True)
def no_exported_settings(monkeypatch):
    for name in [name for name in os.environ if name.upper().startswith("TRADEPILOT_")]:
        monkeypatch.delenv(name)


def sample() -> bytes:
    # Mixed line endings, comments, spaces, a quoted value, Cyrillic, an empty line, no newline at the end.
    return (
        b"# TradePilot settings\r\n"
        b"TRADEPILOT_PASSWORD_HASH=scrypt$16384$8$1$abc$def\r\n"
        b"\r\n"
        + f"{KEY}={OLD}\n".encode()
        + b"TRADEPILOT_SMTP_PASSWORD='p@ss word'\n"
        + "# тайлбар: Монгол\n".encode("utf-8")
        + b"TRADEPILOT_SESSION_SECRETS_NOTE=not the key\n"
        b"#TRADEPILOT_SESSION_SECRET=commented out\n"
        b"TRADEPILOT_EMAIL_TO=a@example.com"
    )


def run(path, capsys) -> tuple[int, str]:
    code = rs.main(["--env", str(path)])
    out = capsys.readouterr()
    return code, out.out + out.err


def test_only_the_secret_line_changes_byte_for_byte(tmp_path, capsys):
    env = tmp_path / ".env"
    env.write_bytes(sample())
    code, output = run(env, capsys)
    assert code == 0
    before, after = sample().splitlines(keepends=True), env.read_bytes().splitlines(keepends=True)
    assert len(before) == len(after)
    changed = [i for i, (a, b) in enumerate(zip(before, after)) if a != b]
    assert changed == [3]  # the one KEY line; the commented one and the look-alike key stay
    line = after[3]
    assert line.startswith(f"{KEY}=".encode()) and line.endswith(b"\n") and not line.endswith(b"\r\n")
    secret = line[len(KEY) + 1 : -1].decode()
    assert secret != OLD and len(secret) >= 43  # 48 random bytes, URL-safe
    assert secret not in output and OLD not in output  # nothing secret is printed
    assert "set_password" in output  # the reminder
    assert Settings(_env_file=str(env)).session_secret.get_secret_value() == secret


def test_running_it_twice_gives_two_different_secrets_and_keeps_the_rest(tmp_path, capsys):
    env = tmp_path / ".env"
    env.write_bytes(sample())
    run(env, capsys)
    first = env.read_bytes()
    run(env, capsys)
    second = env.read_bytes()
    assert first != second
    a, b = first.splitlines(keepends=True), second.splitlines(keepends=True)
    assert [x for i, x in enumerate(a) if i != 3] == [x for i, x in enumerate(b) if i != 3]


def test_an_old_cookie_is_refused_after_the_rotation(tmp_path, capsys):
    env = tmp_path / ".env"
    env.write_bytes(sample())
    cookie = auth.new_token(OLD, 1_000_000.0, 12)
    assert auth.token_valid(cookie, OLD, 1_000_100.0)
    run(env, capsys)
    secret = Settings(_env_file=str(env)).session_secret.get_secret_value()
    assert not auth.token_valid(cookie, secret, 1_000_100.0)


def test_crlf_line_export_prefix_and_byte_order_mark_are_kept(tmp_path, capsys):
    env = tmp_path / ".env"
    env.write_bytes(b"\xef\xbb\xbf" + f"{KEY} = {OLD}\r\n".encode() + b"export TRADEPILOT_X=1\r\n" + f"export {KEY}={OLD}\r\n".encode())
    run(env, capsys)
    lines = env.read_bytes().splitlines(keepends=True)
    # The key, its spaces and the BOM stay; the old value (with the space after "=") goes.
    assert lines[0].startswith(b"\xef\xbb\xbf" + f"{KEY} =".encode()) and lines[0].endswith(b"\r\n")
    assert lines[1] == b"export TRADEPILOT_X=1\r\n"
    assert lines[2].startswith(f"export {KEY}=".encode()) and lines[2].endswith(b"\r\n")
    assert OLD.encode() not in env.read_bytes()


def test_without_the_line_one_is_added_at_the_end(tmp_path, capsys):
    env = tmp_path / ".env"
    env.write_bytes(b"TRADEPILOT_SYMBOL=XAUUSD")
    code, output = run(env, capsys)
    assert code == 0 and "added" in output
    data = env.read_bytes()
    assert data.startswith(b"TRADEPILOT_SYMBOL=XAUUSD\n" + f"{KEY}=".encode()) and data.endswith(b"\n")


def test_a_missing_file_is_not_created(tmp_path, capsys):
    env = tmp_path / "nothing.env"
    code, output = run(env, capsys)
    assert code == 1 and not env.exists() and "Nothing was changed" in output
    assert not (tmp_path / "nothing.env.new").exists()


def test_the_default_path_is_the_env_of_the_current_folder(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_bytes(f"{KEY}={OLD}\n".encode())
    assert rs.main([]) == 0
    capsys.readouterr()
    assert OLD.encode() not in (tmp_path / ".env").read_bytes()
    assert not (tmp_path / ".env.new").exists()
