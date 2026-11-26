from __future__ import annotations

import pytest

from app.passwords import sha512_crypt


def test_reference_vector():
    # Verified against `openssl passwd -6 -salt saltstring 'Hello world!'`
    # (glibc sha512-crypt reference implementation).
    result = sha512_crypt("Hello world!", salt="saltstring")
    assert result == (
        "$6$saltstring$"
        "svn8UoSVapNtMuq1ukKS4tPQd8iKwSMHWjl/O817G3uBnIFNjnQJuesI68u4OTLiBFdcbYEdFCoEOfaS35inz1"
    )


def test_rounds_prefix():
    result = sha512_crypt("Hello world!", salt="saltstring", rounds=10000)
    assert result.startswith("$6$rounds=10000$saltstring$")
    assert len(result.rsplit("$", 1)[1]) == 86


def test_random_salt_and_format():
    result = sha512_crypt("correct horse battery staple")
    parts = result.split("$")
    assert parts[1] == "6"
    assert 1 <= len(parts[2]) <= 16
    assert len(parts[3]) == 86


def test_deterministic_for_same_salt():
    assert sha512_crypt("pw", salt="abc") == sha512_crypt("pw", salt="abc")


def test_empty_password_rejected():
    with pytest.raises(ValueError):
        sha512_crypt("")
