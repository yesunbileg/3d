from gametoblend import pipeline


def test_decoder_dependency_changes_invalidate_qualification(monkeypatch):
    monkeypatch.setattr(pipeline, "blender_executable", lambda: None)
    versions = {"Pillow": "12.1", "UnityPy": "1.25.4", "PyYAML": "6.0.3"}
    monkeypatch.setattr(pipeline, "version", lambda name: versions.get(name, "unchanged"))
    before = pipeline.toolchain()
    versions["Pillow"] = "13.0"
    after = pipeline.toolchain()
    assert before != after
    assert "Pillow 13.0" in after
    assert "UnityPy 1.25.4" in after
