"""Общи фикстури за тестовете."""

import pytest


@pytest.fixture(autouse=True)
def _no_real_token(monkeypatch):
    """Маха TMDB_TOKEN от средата по време на всеки тест.

    Първо setenv, после delenv: така monkeypatch запомня и двете
    промени и след теста връща средата точно както е била.
    """
    monkeypatch.setenv("TMDB_TOKEN", "placeholder")
    monkeypatch.delenv("TMDB_TOKEN")
