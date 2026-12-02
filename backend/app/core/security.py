
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, VerificationError


password_hasher = PasswordHasher()
# Keep nonexistent usernames on the same Argon2 verification path as real
# accounts. The random plaintext is discarded and is never used as a secret.
DUMMY_PASSWORD_HASH = password_hasher.hash(secrets.token_urlsafe(32))


def hash_password(password: str) -> str:
    """Hash a password using Argon2."""
    return password_hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Verify a password against its stored hash."""

    try:
        return password_hasher.verify(password_hash, password)

    except (VerifyMismatchError, VerificationError):
        return False
