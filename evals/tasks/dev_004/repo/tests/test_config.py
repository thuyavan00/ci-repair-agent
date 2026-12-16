import pytest

from appcfg import load_settings


def test_default_settings(monkeypatch):
    monkeypatch.delenv("APPCFG_ENV", raising=False)
    s = load_settings()
    assert (s.env, s.debug, s.log_level, s.workers) == ("default", False, "INFO", 4)


def test_environment_section_overrides_defaults():
    s = load_settings("production")
    assert s.workers == 16 and s.log_level == "INFO"


def test_env_var_selects_environment(monkeypatch):
    monkeypatch.setenv("APPCFG_ENV", "development")
    assert load_settings().debug is True


def test_env_var_overrides(monkeypatch):
    monkeypatch.setenv("APPCFG_WORKERS", "8")
    monkeypatch.setenv("APPCFG_LOG_LEVEL", "warning")
    s = load_settings("default")
    assert s.workers == 8 and s.log_level == "WARNING"


def test_unknown_environment():
    with pytest.raises(KeyError):
        load_settings("staging")
