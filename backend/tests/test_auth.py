"""Login building blocks: the password hash, the session token and the guessing brake."""

from __future__ import annotations

import base64
import hashlib
import hmac

import pytest

from backend.app import auth

PASSWORD = "correct horse battery"
SALT = bytes(range(16))
HASH = auth.hash_password(PASSWORD, SALT)  # hashed once: scrypt is slow on purpose
SECRET = "a-session-secret-for-tests"
NOW = 1_795_000_000.0


def stored(**changes: str) -> str:
    """HASH with some of its six parts replaced."""
    parts = dict(zip(("scheme", "n", "r", "p", "salt", "key"), HASH.split("$")))
    parts.update(changes)
    return "$".join(parts.values())


# --- password hash -------------------------------------------------------------


def test_the_right_password_verifies_against_its_hash():
    assert auth.verify_password(PASSWORD, HASH) is True


def test_the_hash_is_scrypt_with_its_cost_and_never_holds_the_password():
    scheme, n, r, p, salt, key = HASH.split("$")
    # Changed on purpose (2026-12-17 audit): new hashes N=2**14, r=8, p=5 (p=1 before); a stored hash keeps its cost.
    assert (scheme, n, r, p) == ("scrypt", "16384", "8", "5")
    assert PASSWORD not in HASH and "=" not in HASH
    # Computed here without auth.py: the key really is scrypt over password and salt.
    expected = hashlib.scrypt(PASSWORD.encode("utf-8"), salt=SALT, n=2**14, r=8, p=5, dklen=32)  # default maxmem
    assert base64.urlsafe_b64decode(key + "=") == expected
    assert base64.urlsafe_b64decode(salt + "==") == SALT


def test_every_hash_gets_its_own_salt():
    first, second = auth.hash_password(PASSWORD), auth.hash_password(PASSWORD)
    assert first != second
    assert auth.verify_password(PASSWORD, first) and auth.verify_password(PASSWORD, second)


@pytest.mark.parametrize(
    "wrong",
    [
        "correct horse batterY",
        "correct horse battery ",
        " correct horse battery",
        "CORRECT HORSE BATTERY",
        "correct horse",
        "x",
    ],
)
def test_a_wrong_password_is_refused(wrong):
    assert auth.verify_password(wrong, HASH) is False


def test_a_unicode_password_round_trips_and_is_compared_exactly():
    password = "нууц үг 🔑 арван"
    kept = auth.hash_password(password)
    assert auth.verify_password(password, kept)
    assert not auth.verify_password("нууц уг 🔑 арван", kept)  # one letter differs: ү and у
    assert not auth.verify_password(password, HASH)


def test_empty_and_oversized_passwords_are_refused_without_hashing(monkeypatch):
    def no_hashing(*args, **kwargs):
        raise AssertionError("scrypt must not run for a password that is refused outright")

    monkeypatch.setattr(auth.hashlib, "scrypt", no_hashing)
    for password in ("", "x" * 1025, "ү" * 513):  # the limit is 1024 bytes, not characters
        with pytest.raises(ValueError):
            auth.hash_password(password)
        assert auth.verify_password(password, HASH) is False


def test_the_longest_allowed_password_still_works():
    password = "x" * auth.MAX_PASSWORD_BYTES
    assert auth.verify_password(password, auth.hash_password(password))


MALFORMED = [
    "",
    "plain text",
    PASSWORD,  # the password itself pasted into .env instead of its hash must not log anyone in
    "scrypt$1$2",
    HASH + "$extra",
    stored(scheme="bcrypt"),
    stored(scheme="SCRYPT"),
    stored(n="x"),
    stored(n="16384.0"),
    stored(n="0"),
    stored(n="15"),  # not a power of two
    stored(n="-16384"),
    stored(n=str(2**30)),  # more memory than scrypt may take
    stored(n=str(2**70)),
    stored(r="0"),
    stored(p="0"),
    stored(p="99999999999"),
    stored(salt="!!!", key="???"),
    stored(salt="давс", key="түлхүүр"),
    stored(key=""),
    stored(key="a"),
    stored(salt=""),
    stored(key=HASH.split("$")[5][::-1]),  # well formed, simply another key
]


@pytest.mark.parametrize("value", MALFORMED)
def test_a_malformed_stored_hash_matches_nothing_and_never_raises(value):
    assert auth.verify_password(PASSWORD, value) is False


def test_a_password_that_cannot_be_encoded_is_refused_not_an_error():
    assert auth.verify_password("\ud800", HASH) is False  # a lone surrogate, as broken JSON can carry


def test_a_cut_off_stored_hash_matches_nothing():
    key = base64.urlsafe_b64decode(HASH.split("$")[5] + "=")
    for kept_bytes in (31, 8, 1):
        cut = stored(key=base64.urlsafe_b64encode(key[:kept_bytes]).decode("ascii").rstrip("="))
        assert auth.verify_password(PASSWORD, cut) is False, f"a key cut to {kept_bytes} byte(s) still verifies"


# --- session token ---------------------------------------------------------------


def test_a_token_is_valid_until_its_expiry_and_not_a_second_longer():
    token = auth.new_token(SECRET, NOW, 12)
    assert auth.token_valid(token, SECRET, NOW)
    assert auth.token_valid(token, SECRET, NOW + 12 * 3600 - 1)
    assert not auth.token_valid(token, SECRET, NOW + 12 * 3600)
    assert not auth.token_valid(token, SECRET, NOW + 13 * 3600)


def test_a_token_never_holds_the_secret():
    assert SECRET not in auth.new_token(SECRET, NOW, 12)


def test_a_token_with_a_later_expiry_and_the_old_signature_is_refused():
    expires, signature = auth.new_token(SECRET, NOW, 1).split(".")
    assert auth.token_valid(f"{expires}.{signature}", SECRET, NOW)
    assert not auth.token_valid(f"{int(expires) + 86400}.{signature}", SECRET, NOW)
    assert not auth.token_valid(f"{int(expires) + 1}.{signature}", SECRET, NOW)


def test_a_token_with_a_changed_signature_is_refused():
    expires, signature = auth.new_token(SECRET, NOW, 1).split(".")
    flipped = ("0" if signature[0] != "0" else "1") + signature[1:]
    assert not auth.token_valid(f"{expires}.{flipped}", SECRET, NOW)
    assert not auth.token_valid(f"{expires}.{signature[:-1]}", SECRET, NOW)
    assert not auth.token_valid(f"{expires}.{signature}0", SECRET, NOW)


def test_a_token_signed_with_another_secret_is_refused():
    token = auth.new_token("somebody else's secret", NOW, 12)
    assert not auth.token_valid(token, SECRET, NOW)


def test_without_a_secret_no_token_is_made_and_none_is_accepted():
    with pytest.raises(ValueError):
        auth.new_token("", NOW, 12)
    assert not auth.token_valid(auth.new_token(SECRET, NOW, 12), "", NOW)
    # A token "signed" with the empty key, as anyone could compute it, opens nothing either.
    expires = int(NOW + 3600)
    signature = hmac.new(b"", f"session:{expires}".encode("ascii"), hashlib.sha256).hexdigest()
    assert not auth.token_valid(f"{expires}.{signature}", "", NOW)


@pytest.mark.parametrize(
    "token",
    [
        None,
        "",
        "garbage",
        ".",
        "1.",
        ".abc",
        "a.b.c",
        "1.2.3",
        "soon.abcdef",
        "1e12.abcdef",
        "9" * 40 + ".abcdef",
        str(int(NOW) + 3600),
        f"{int(NOW) + 3600}.",
    ],
)
def test_a_malformed_token_is_refused_without_an_error(token):
    assert auth.token_valid(token, SECRET, NOW) is False


def test_a_token_with_non_ascii_characters_is_refused_without_an_error():
    assert auth.token_valid("1999999999.é", SECRET, NOW) is False


# --- throttle ------------------------------------------------------------------------


def fail(throttle: auth.Throttle, times: int, now: float = NOW) -> None:
    for _ in range(times):
        throttle.failed(now)


def test_four_wrong_tries_cost_nothing_and_the_fifth_starts_a_thirty_second_pause():
    throttle = auth.Throttle()
    assert throttle.wait(NOW) == 0
    fail(throttle, 4)
    assert throttle.wait(NOW) == 0
    fail(throttle, 1)
    assert throttle.wait(NOW) == 30


def test_the_pause_doubles_with_every_further_failure_up_to_fifteen_minutes():
    throttle = auth.Throttle()
    fail(throttle, 4)
    pauses = []
    for _ in range(8):
        throttle.failed(NOW)
        pauses.append(throttle.wait(NOW))
    assert pauses == [30, 60, 120, 240, 480, 900, 900, 900]


def test_the_pause_runs_down_with_the_clock_and_never_goes_negative():
    throttle = auth.Throttle()
    fail(throttle, 5)
    assert throttle.wait(NOW + 10) == 20
    assert throttle.wait(NOW + 29.5) == 0.5
    assert throttle.wait(NOW + 30) == 0
    assert throttle.wait(NOW + 86400) == 0


def test_the_pause_counts_from_the_latest_failure():
    throttle = auth.Throttle()
    fail(throttle, 5)
    throttle.failed(NOW + 30)  # the sixth, right after the first pause ran out
    assert throttle.wait(NOW + 30) == 60
    assert throttle.wait(NOW + 89) == 1


def test_a_success_clears_the_count_and_the_pause():
    throttle = auth.Throttle()
    fail(throttle, 7)
    throttle.succeeded()
    assert throttle.wait(NOW) == 0
    fail(throttle, 4)
    assert throttle.wait(NOW) == 0  # counting started again from nothing
    fail(throttle, 1)
    assert throttle.wait(NOW) == 30


def test_the_pause_stays_at_its_ceiling_however_long_the_guessing_goes_on():
    throttle = auth.Throttle()
    fail(throttle, 1100)
    assert throttle.wait(NOW) == auth.Throttle.MAX_PAUSE


# --- per address, with a global net (the site is public behind Tailscale Funnel) ----------------------------


def test_one_address_cannot_lock_another_out():
    throttle = auth.Throttle()
    for _ in range(20):
        throttle.failed(NOW, "203.0.113.7")
    assert throttle.wait(NOW, "203.0.113.7") == 900
    assert throttle.wait(NOW, "198.51.100.20") == 0  # the owner, elsewhere, is not held up
    throttle.succeeded("198.51.100.20")
    assert throttle.wait(NOW, "203.0.113.7") == 900  # a success clears only its own address


def test_one_address_alone_never_switches_the_global_net_on():
    throttle = auth.Throttle()
    now, tries = NOW, 0
    while now < NOW + 3 * auth.Throttle.GLOBAL_WINDOW:  # guessing as fast as its own pauses allow
        wait = throttle.wait(now, "203.0.113.7")
        if wait:
            now += wait
            continue
        throttle.failed(now, "203.0.113.7")
        tries += 1
        assert len(throttle._recent) <= 9 < auth.Throttle.GLOBAL_FREE
        assert throttle.wait(now, "198.51.100.20") == 0
    assert tries >= 11


def test_many_addresses_switch_on_a_short_spacing_for_everyone_never_a_lock_out():
    throttle = auth.Throttle()
    for k in range(auth.Throttle.GLOBAL_FREE):
        throttle.failed(NOW, f"10.0.{k // 250}.{k % 250}")
    assert throttle.wait(NOW, "198.51.100.20") == 0  # 30 in the window: not yet
    throttle.failed(NOW, "10.9.9.9")
    assert throttle.wait(NOW, "198.51.100.20") == auth.Throttle.GLOBAL_SPACING  # a few seconds, not minutes
    assert throttle.wait(NOW + auth.Throttle.GLOBAL_SPACING, "198.51.100.20") == 0
    assert throttle.wait(NOW + auth.Throttle.GLOBAL_WINDOW, "198.51.100.20") == 0  # the window runs out


def attack(throttle: auth.Throttle, keys: list[str], owner_trusted: bool, minutes: int = 60) -> tuple[int, int, int]:
    """Guessers on ``keys`` send a wrong try each time the net's spacing ends (whatever their own pauses
    allow); the owner tries the right password every 10 s. Returns (owner let in, owner refused, wrong tries)."""
    for k in range(auth.Throttle.GLOBAL_FREE + 1):  # the net is on
        throttle.failed(NOW, f"10.0.{k // 250}.{k % 250}")
    allowed = refused = wrong = 0
    owner = "198.51.100.20"
    step, now, next_owner = 0.05, NOW, NOW + 1.0
    turn = 0
    while now < NOW + minutes * 60:
        if throttle.wait(now, "192.0.2.255") == 0:  # the net's spacing is over (an address with no pause of its own)
            for _ in range(len(keys)):
                key = keys[turn % len(keys)]
                turn += 1
                if throttle.wait(now, key) == 0:
                    throttle.failed(now, key)
                    wrong += 1
                    break  # one wrong try per instant is enough to keep the slot busy
        if now >= next_owner:
            next_owner += 10.0
            if throttle.wait(now, owner, trusted=owner_trusted) == 0:
                allowed += 1
                throttle.succeeded(owner)
            else:
                refused += 1
        now += step
    return allowed, refused, wrong


def test_a_guesser_with_many_addresses_keeps_the_net_busy_but_never_holds_a_browser_that_logged_in_before():
    keys = [f"2001:db8:0:{k:x}::1" for k in range(256)]  # one /56: 256 /64 keys
    allowed, refused, wrong = attack(auth.Throttle(), keys, owner_trusted=False)
    assert refused > 10 * max(allowed, 1) and wrong > 1000  # the shared slot: a new browser is kept waiting
    allowed, refused, wrong = attack(auth.Throttle(), keys, owner_trusted=True)
    assert (allowed, refused) == (360, 0) and wrong > 1000  # the owner's own browser: every try is checked
    # The mass guessing itself stays slowed to one try per spacing.
    assert wrong <= 60 * 60 / auth.Throttle.GLOBAL_SPACING + 1


def test_a_trusted_browser_still_waits_out_its_own_addresses_pause():
    throttle = auth.Throttle()
    fail(throttle, auth.Throttle.FREE_TRIES)
    assert throttle.wait(NOW, trusted=True) == auth.Throttle.FIRST_PAUSE


def test_a_device_token_is_no_session_token_and_the_other_way_round():
    device = auth.new_device_token(SECRET, NOW)
    session = auth.new_token(SECRET, NOW, 12)
    assert auth.device_token_valid(device, SECRET, NOW)
    assert not auth.token_valid(device, SECRET, NOW) and not auth.device_token_valid(session, SECRET, NOW)
    assert not auth.device_token_valid(device, "another-secret", NOW)  # a new secret drops every device
    assert not auth.device_token_valid(device, SECRET, NOW + auth.DEVICE_DAYS * 86400)
    assert not auth.device_token_valid(None, SECRET, NOW) and not auth.device_token_valid("x.y", SECRET, NOW)
    with pytest.raises(ValueError):
        auth.new_device_token("", NOW)


def test_ipv6_addresses_count_per_64_block_and_mapped_ipv4_as_ipv4():
    throttle = auth.Throttle()
    for k in range(auth.Throttle.FREE_TRIES):
        throttle.failed(NOW, f"2001:db8:1:2::{k + 1:x}")  # five addresses of one block
    assert throttle.wait(NOW, "2001:db8:1:2:ffff::9") == 30
    assert throttle.wait(NOW, "2001:db8:1:3::1") == 0
    assert auth.Throttle.key("::ffff:203.0.113.7") == "203.0.113.7"
    assert auth.Throttle.key("forwarded:invalid") == "forwarded:invalid"


def test_the_remembered_addresses_are_bounded(monkeypatch):
    monkeypatch.setattr(auth.Throttle, "MAX_ADDRESSES", 50)
    throttle = auth.Throttle()
    for k in range(200):
        throttle.failed(NOW + k, f"10.1.{k // 250}.{k % 250}")
    assert len(throttle._addresses) <= 50


# --- 2026-12-17 audit: one spelling per token, a bounded stored-hash cost ----------------------------------------


@pytest.mark.parametrize("prefix", ["0", "00", "+", " ", "\t"])
def test_a_token_written_another_way_is_refused(prefix):
    # int() reads all of these as the same expiry: a copy of a logged-out cookie written so must not work.
    token = auth.new_token(SECRET, 1_000.0, 1)
    raw, signature = token.split(".")
    assert auth.token_valid(token, SECRET, 1_000.0) is True
    assert auth.token_valid(f"{prefix}{raw}.{signature}", SECRET, 1_000.0) is False


def test_underscores_and_other_scripts_digits_in_the_expiry_are_refused():
    token = auth.new_token(SECRET, 1_000.0, 1)
    raw, signature = token.split(".")
    arabic = raw.translate(str.maketrans("0123456789", "\u0660\u0661\u0662\u0663\u0664\u0665\u0666\u0667\u0668\u0669"))
    for spelled in (raw[:1] + "_" + raw[1:], arabic, raw + " "):
        assert int(spelled) == int(raw)  # what made the copies work
        assert auth.token_valid(f"{spelled}.{signature}", SECRET, 1_000.0) is False
    assert auth.token_valid(f"0.{auth._sign(SECRET, 0)}", SECRET, -1.0) is False  # no expiry at or before 0


def test_an_older_cheaper_hash_still_verifies_and_an_absurd_cost_is_refused_without_computing(monkeypatch):
    old = hashlib.scrypt(PASSWORD.encode("utf-8"), salt=SALT, n=2**14, r=8, p=1, dklen=32)
    stored = "$".join(["scrypt", "16384", "8", "1", auth._b64(SALT), auth._b64(old)])
    assert auth.verify_password(PASSWORD, stored) is True  # the owner's hash made before 2026-12-17 keeps working
    calls = []
    monkeypatch.setattr(auth.hashlib, "scrypt", lambda *a, **k: calls.append(k) or b"")
    for n, r, p in ((2**24, 8, 1), (2**14, 32, 1), (2**14, 8, 1000), (2**14, 0, 1), (2**14, 8, 0), (1, 8, 1)):
        absurd = "$".join(["scrypt", str(n), str(r), str(p), auth._b64(SALT), auth._b64(old)])
        assert auth.verify_password(PASSWORD, absurd) is False, (n, r, p)
    assert calls == []


def test_a_new_hash_needs_no_more_memory_than_the_standard_librarys_default():
    # So a server still running the code from before 2026-12-17 (no maxmem) can check a password set now.
    scheme, n, r, p, salt, key = auth.hash_password(PASSWORD, SALT).split("$")
    expected = hashlib.scrypt(PASSWORD.encode("utf-8"), salt=SALT, n=int(n), r=int(r), p=int(p), dklen=32)
    assert base64.urlsafe_b64decode(key + "=") == expected
