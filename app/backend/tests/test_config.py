import pytest
from pydantic import ValidationError

from app.core.config import Settings


@pytest.mark.parametrize("environment", ["dev", "prod"])
def test_auth_disabled_is_refused_outside_test_environment(environment):
    with pytest.raises(ValidationError, match="AUTH_DISABLED"):
        Settings(auth_disabled=True, environment=environment)


def test_auth_disabled_is_refused_from_environment_variables(monkeypatch):
    monkeypatch.setenv("AUTH_DISABLED", "true")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    with pytest.raises(ValidationError, match="AUTH_DISABLED"):
        Settings()


def test_auth_disabled_is_allowed_in_test_environment():
    settings = Settings(auth_disabled=True, environment="test")
    assert settings.auth_disabled is True


def test_auth_enabled_starts_in_any_environment():
    assert Settings(auth_disabled=False, environment="prod").auth_disabled is False
