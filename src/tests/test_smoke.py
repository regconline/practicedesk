import pytest
from django.test import Client


@pytest.mark.django_db
def test_healthz_ok() -> None:
    response = Client().get("/healthz")
    assert response.status_code == 200
    assert response.content == b"ok"


def test_settings_use_south_african_defaults() -> None:
    from django.conf import settings

    assert settings.TIME_ZONE == "Africa/Johannesburg"
    assert settings.LANGUAGE_CODE == "en-za"
