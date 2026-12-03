import pytest

from agent.security import (
    ValidationError,
    decrypt,
    encrypt,
    hash_password,
    hash_token,
    new_token,
    normalize_email,
    verify_password,
)


def test_password_hash_and_verify():
    h = hash_password("correct horse")
    assert verify_password("correct horse", h)
    assert not verify_password("wrong", h)


@pytest.mark.parametrize("bad", ["short", "x" * 73])
def test_password_rules(bad):
    with pytest.raises(ValidationError):
        hash_password(bad)


def test_email_normalized_and_validated():
    assert normalize_email("  Foo@Example.COM ") == "foo@example.com"
    with pytest.raises(ValidationError):
        normalize_email("not-an-email")


def test_tokens_are_random_and_hash_is_stable():
    a, b = new_token(), new_token()
    assert a != b and len(a) >= 40
    assert hash_token(a) == hash_token(a) != hash_token(b)


def test_encrypt_roundtrip_and_not_plaintext():
    secret = "1//refresh-token"
    blob = encrypt(secret)
    assert secret not in blob
    assert decrypt(blob) == secret
