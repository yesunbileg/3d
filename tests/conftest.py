"""Shared Blender test prerequisite; missing Blender must fail, not skip."""
import pytest

from gametoblend.isolation import blender_executable


@pytest.fixture
def required_blender():
    try:
        blender = blender_executable()
    except RuntimeError as exc:
        pytest.fail(f"Blender is required but was not found; set GAMETOBLEND_BLENDER: {exc}", pytrace=False)
    if blender is None:
        pytest.fail("Blender is required but was not found; set GAMETOBLEND_BLENDER.", pytrace=False)
    return blender
