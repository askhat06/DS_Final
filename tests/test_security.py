from app.core.security import (
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)


def test_password_hash():
    hashed = hash_password("secret123")
    assert verify_password("secret123", hashed)
    assert not verify_password("wrong", hashed)


def test_token_has_user_and_role():
    payload = decode_access_token(create_access_token(1, "ADMIN"))
    assert payload["sub"] == "1"
    assert payload["role"] == "ADMIN"
