from types import SimpleNamespace

import pytest
from UnityPy.exceptions import TypeTreeError

from gametoblend import unity


@pytest.mark.parametrize("error", [ValueError("invalid asset data"), TypeTreeError("invalid typetree", [])])
def test_dependency_discovery_skips_known_read_errors(tmp_path, error):
    def fail(_):
        raise error

    cache = unity.UnityCache(SimpleNamespace(get=fail), tmp_path)
    renderer = SimpleNamespace(type=SimpleNamespace(name="SkinnedMeshRenderer"))
    assert not cache.has_selected_dependency([renderer], {"Mesh": {1}, "AnimationClip": set()})


def test_dependency_discovery_surfaces_unexpected_errors(tmp_path):
    def fail(_):
        raise RuntimeError("unexpected discovery failure")

    cache = unity.UnityCache(SimpleNamespace(get=fail), tmp_path)
    renderer = SimpleNamespace(type=SimpleNamespace(name="SkinnedMeshRenderer"))
    with pytest.raises(RuntimeError, match="unexpected discovery failure"):
        cache.has_selected_dependency([renderer], {"Mesh": {1}, "AnimationClip": set()})


def test_name_discovery_surfaces_unexpected_errors(tmp_path, monkeypatch):
    serial = object()
    reader = SimpleNamespace(type=SimpleNamespace(name="Mesh"), assets_file=serial, path_id=1)

    def read_record(_reader, name=None, scope=None):
        if name is None:
            raise RuntimeError("unexpected name discovery failure")
        return {"name": name, "id": "reader", "category": "Objects"}

    graph = SimpleNamespace(sources={serial: ("fixtures.assets",)}, readers=[reader], object_record=read_record)
    monkeypatch.setattr(unity, "UnityGraph", lambda *_: graph)
    with pytest.raises(RuntimeError, match="unexpected name discovery failure"):
        unity.extract(tmp_path, tmp_path, {"unity-native": []}, only="asset")
