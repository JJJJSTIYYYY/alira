"""Salted password storage using the standard library's PBKDF2 implementation."""

from hashlib import pbkdf2_hmac
from hmac import compare_digest
from secrets import token_bytes

_ITERATIONS = 600_000


def hash_password(password: str) -> str:
    """Encode a validated password with a fresh salt and its work factor.

    Call this CPU-bound function in a worker thread when using an async service.
    The returned string, rather than the input password, belongs in users.password.
    """
    salt = token_bytes(16)
    digest = pbkdf2_hmac("sha256", password.encode(), salt, _ITERATIONS)
    return f"pbkdf2_sha256${_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, encoded: str | None) -> bool:
    """Compare a password with a stored hash without accepting unset passwords.

    Unset passwords use the same derivation cost as an existing account. Encoded
    hashes are application-owned records; malformed records raise ValueError.
    This function also belongs in a worker thread when called asynchronously.
    """
    if encoded is None:
        iterations, salt, expected = _ITERATIONS, bytes(16), bytes(32)
    else:
        algorithm, rounds, salt_hex, digest_hex = encoded.split("$")
        if algorithm != "pbkdf2_sha256":
            raise ValueError("Unsupported stored password format")
        iterations, salt, expected = (
            int(rounds),
            bytes.fromhex(salt_hex),
            bytes.fromhex(digest_hex),
        )
    digest = pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    matches = compare_digest(digest, expected)
    return encoded is not None and matches
