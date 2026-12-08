from __future__ import annotations
import uuid
from backend.app.utils.passwords import hash_password, hash_token, verify_password
from backend.app.utils.tokens import (
    create_access_token,
    create_media_token,
    decode_access_claims,
    decode_access_token,
    decode_media_claims,
)

def test_password_hash_and_verify_roundtrip():
    hashed = hash_password("secret123")
    assert hashed != "secret123"
    assert verify_password("secret123", hashed) is True
    assert verify_password("wrong", hashed) is False

def test_hash_token_is_stable_sha256():
    assert hash_token("abc") == hash_token("abc")
    assert hash_token("abc") != hash_token("abcd")

def test_access_token_encode_decode_roundtrip():
    user_id = uuid.uuid4()
    token = create_access_token(user_id, uuid.uuid4())
    assert decode_access_token(token) == user_id
    assert decode_access_token('invalid') is None


def test_media_token_isolation():
    user_id = uuid.uuid4()
    session_id = uuid.uuid4()
    access_token = create_access_token(user_id, session_id)
    media_token = create_media_token(user_id, session_id)

    assert decode_access_claims(media_token) is None
    assert decode_access_token(media_token) is None
    assert decode_media_claims(access_token) is None

    media_claims = decode_media_claims(media_token)
    assert media_claims is not None
    assert media_claims["sub"] == str(user_id)
    assert media_claims["sid"] == str(session_id)
    assert media_claims["typ"] == "media"
