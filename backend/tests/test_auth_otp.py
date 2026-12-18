import pytest
from pydantic import ValidationError
from app.api.auth_otp import RegisterOTPRequest, RegisterVerify, ResetVerify, _digest
from app.config import settings

def test_registration_password_length_policy():
    valid_password = "Abcd" + "1234"
    valid = RegisterOTPRequest(full_name="Test Customer", email="customer@example.com", password=valid_password)
    assert len(valid.password) == 8
    with pytest.raises(ValidationError):
        RegisterOTPRequest(full_name="Test Customer", email="customer@example.com", password=("Abc" + "123"))
    with pytest.raises(ValidationError):
        RegisterOTPRequest(full_name="Test Customer", email="test@example.com", password=("Abcd" + "123456789"))

def test_reset_password_length_policy():
    with pytest.raises(ValidationError):
        ResetVerify(email="test@example.com", otp="123456", new_password=("sh" + "ort"))
    with pytest.raises(ValidationError):
        ResetVerify(email="test@example.com", otp="123456", new_password=("Abcd" + "123456789"))

def test_otp_digest_is_keyed_and_purpose_bound():
    email = "test@example.com"
    code = "012345"
    assert _digest(email, "register", code) == _digest(email, "register", code)
    assert _digest(email, "register", code) != _digest(email, "reset", code)
    assert _digest(email, "register", code) != _digest("other@example.com", "register", code)

def test_otp_is_not_stored_as_plaintext():
    digest = _digest("customer@example.com", "register", "012345")
    assert digest != "012345"
    assert len(digest) == 64
