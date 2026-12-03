"""Check APP_ENCRYPTION_KEY is a valid key by encrypting and decrypting a sample."""

from cryptography.fernet import Fernet

from _common import env, main

NAME = "Encryption key"


def check() -> str:
    f = Fernet(env("APP_ENCRYPTION_KEY").encode())
    assert f.decrypt(f.encrypt(b"round-trip")) == b"round-trip"
    return "valid key, encrypt/decrypt works"


if __name__ == "__main__":
    main(check, NAME)
