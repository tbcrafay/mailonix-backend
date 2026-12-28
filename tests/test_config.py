import pytest
from pydantic import ValidationError

from mailonix.config import Settings


@pytest.fixture
def clean_env(monkeypatch):
    """Terminal mein lage variables (maslan $env:LAB_TRUST_XCLIENT) defaults ke test ko kharab na karein."""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)


def test_defaults_without_env_file(clean_env):
    s = Settings(_env_file=None)
    assert s.ti_mode == "mock"
    assert s.delivery == "mailpit"
    assert s.scan_timeout_seconds == 10.0
    assert s.lab_trust_xclient is False
    assert s.gmail_mode == "rehearsal" and s.encryption_key == ""   # B2b: switch default rehearsal


def test_env_overrides(monkeypatch):
    monkeypatch.setenv("TI_MODE", "hybrid")
    monkeypatch.setenv("SCAN_TIMEOUT_SECONDS", "4.5")
    s = Settings(_env_file=None)
    assert s.ti_mode == "hybrid"
    assert s.scan_timeout_seconds == 4.5


def test_bad_ti_mode_rejected(monkeypatch):
    monkeypatch.setenv("TI_MODE", "online")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)
