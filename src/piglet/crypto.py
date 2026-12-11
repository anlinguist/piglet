"""Application-level encryption for provider credentials and attached files.

Plaid access tokens are the one thing in the database that grants live access to a
bank, so they are Fernet-encrypted before they reach SQLite. A copied database file
(or a backup) is useless without the key, which lives in Secret Manager. Files people attach in conversations are sealed with the
same key before they're written to disk (attachments.py).
"""

from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken


class CredentialError(Exception):
    pass


class CredentialBox:
    def __init__(self, key: bytes | str) -> None:
        self._fernet = Fernet(key)

    def seal(self, secret: str) -> bytes:
        return self._fernet.encrypt(secret.encode("utf-8"))

    def open(self, ciphertext: bytes) -> str:
        try:
            return self._fernet.decrypt(ciphertext).decode("utf-8")
        except InvalidToken:
            raise CredentialError("could not decrypt credential (wrong key or corrupt row)") from None

    # Files attached in conversations (attachments.py) are sealed with the same key.
    def seal_bytes(self, data: bytes) -> bytes:
        return self._fernet.encrypt(data)

    def open_bytes(self, ciphertext: bytes) -> bytes:
        try:
            return self._fernet.decrypt(ciphertext)
        except InvalidToken:
            raise CredentialError("could not decrypt file (wrong key or corrupt file)") from None


def generate_key() -> str:
    return Fernet.generate_key().decode("ascii")
