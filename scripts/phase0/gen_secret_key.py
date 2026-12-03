"""Print a new encryption key for APP_ENCRYPTION_KEY (used to encrypt Gmail tokens in the DB)."""

from cryptography.fernet import Fernet

if __name__ == "__main__":
    print(Fernet.generate_key().decode())
