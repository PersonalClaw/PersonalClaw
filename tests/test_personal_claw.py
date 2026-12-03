"""Tests for PersonalClaw package."""

import pytest

import personalclaw

pytestmark = pytest.mark.quick


def test_version():
    assert personalclaw.__version__
