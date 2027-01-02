"""Тестове за app.console."""

import io
import sys

import pytest

from app.console import use_utf8_output


@pytest.mark.parametrize("stream", [None, io.StringIO()])
def test_streams_without_reconfigure_are_left_alone(monkeypatch, stream):
    monkeypatch.setattr(sys, "stdout", stream)
    monkeypatch.setattr(sys, "stderr", stream)
    use_utf8_output()  # не бива да хвърля грешка


def test_each_stream_is_checked_separately(monkeypatch):
    # stdout може да се превключи, stderr - не (това чупеше load_catalog).
    out = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    use_utf8_output()
    assert out.encoding == "utf-8"
