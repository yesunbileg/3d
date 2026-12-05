"""Exercise effect evidence and the verified static line path with original Unity records."""
import json

import pytest

from gametoblend.common import file_hash
from gametoblend.indexing import source_index
from gametoblend.isolation import blender_executable
from gametoblend.pipeline import run
from tests.fixture import bundle, CAB, filled, game_object, material, ptr, serialize, transform, vec, version_tree


def color(r, g, b, a):
    return dict(zip("rgba", (r, g, b, a), strict=True))


def fixture(tmp_path, *, line_enabled=True):
    src = tmp_path / "effects.bundle"
    shader = filled(version_tree("Shader"))
    shader["m_ParsedForm"]["m_Name"] = "Unlit/Color"
    line = filled(version_tree("LineRenderer"), {
        "m_GameObject": ptr(1), "m_Enabled": line_enabled, "m_Materials": [ptr(40)],
        "m_Positions": [vec(1, 2, 0), vec(4, 2, 0)],
    })
    parameters = line["m_Parameters"]
    parameters.update(alignment=1, widthMultiplier=0.5)
    parameters["widthCurve"]["m_Curve"] = [
        {"time": time, "value": 0.5, "inSlope": 0, "outSlope": 0, "weightedMode": 0,
         "inWeight": 0, "outWeight": 0}
        for time in (0, 1)
    ]
    parameters["colorGradient"].update(
        key0=color(0.25, 0.5, 0.75, 1), key1=color(0.25, 0.5, 0.75, 1),
        ctime1=65535, atime1=65535, m_NumColorKeys=2, m_NumAlphaKeys=2,
    )
    particle = filled(version_tree("ParticleSystem"), {
        "m_GameObject": ptr(11), "lengthInSec": 4, "playOnAwake": True, "simulationSpeed": 1,
    })
    particle["startDelay"]["scalar"] = 0.5
    initial = particle["InitialModule"]
    initial.update(enabled=True, maxNumParticles=16)
    initial["startLifetime"]["scalar"] = 1.5
    initial["startSize"]["scalar"] = 0.375
    initial["startColor"]["maxColor"] = color(0.25, 0.5, 0.75, 1)
    particle["EmissionModule"]["enabled"] = True
    particle["EmissionModule"]["rateOverTime"]["scalar"] = 8
    trail = {
        "m_GameObject": ptr(21), "m_Enabled": True, "m_Materials": [ptr(40)],
        "m_Time": 0.625, "m_Emitting": True, "m_MinVertexDistance": 0.125, "m_Parameters": parameters,
    }
    world_line = line | {"m_GameObject": ptr(31), "m_UseWorldSpace": True}
    objects = {
        1: ("GameObject", game_object("Fixture Line Effect", 2, 3)),
        2: ("Transform", transform(1, (10, 2, 20))),
        3: ("LineRenderer", line),
        11: ("GameObject", game_object("Fixture Particle Effect", 12, 13, 14)),
        12: ("Transform", transform(11)),
        13: ("ParticleSystem", particle),
        14: ("ParticleSystemRenderer", {
            "m_GameObject": ptr(11), "m_Enabled": True, "m_Materials": [ptr(40), ptr(999), ptr()],
            "m_RenderMode": 4, "m_MeshDistribution": 1, "m_SortMode": 2, "m_Mesh": ptr(42), "m_MeshWeighting": 0.75,
            "m_Mesh1": ptr(998), "m_MeshWeighting1": 0.25, "m_Mesh3": ptr(40),
            "m_Pivot": vec(0.125, 0.25, 0.375),
        }),
        21: ("GameObject", game_object("Fixture Trail Effect", 22, 23)),
        22: ("Transform", transform(21)),
        23: ("TrailRenderer", trail),
        31: ("GameObject", game_object("Fixture World Line Effect", 32, 33)),
        32: ("Transform", transform(31, (10, 2, 20))),
        33: ("LineRenderer", world_line),
        40: ("Material", material("Original Effect Finish", (0.375, 0.625, 0.125, 1)) | {"m_Shader": ptr(41)}),
        41: ("Shader", shader),
        42: ("Mesh", {"m_Name": "Particle Mesh Identity"}),
    }
    src.write_bytes(bundle({CAB: (serialize(objects), 0)}))
    return src


def test_unity_effect_source_evidence(tmp_path):
    source = fixture(tmp_path)
    entries = {entry["name"]: entry for entry in source_index(source)["entries"]}
    line = entries["Fixture Line Effect"]
    assert line["status"] == "SOURCE_PASS", line["reasons"] if "reasons" in line else line
    line_effect, = line["effects"]
    assert line_effect["source"]["path_id"] == "3"
    assert line_effect["source"]["file"] == source.name
    assert line_effect["source_properties"]["positions"] == [[1, 2, 0], [4, 2, 0]]
    assert line_effect["source_properties"]["width_multiplier"] == 0.5
    assert line_effect["source_properties"]["color_gradient"]["color_keys"][0]["rgb"] == [0.25, 0.5, 0.75]
    assert line_effect["initially_enabled"] is True
    assert line_effect["materials"][0]["source"]["path_id"] == "40"

    particle = entries["Fixture Particle Effect"]
    assert particle["status"] == "HOLD"
    effect, = particle["effects"]
    assert effect["source"]["path_id"] == "14"
    props = effect["source_properties"]
    assert props["particle_system"]["path_id"] == "13"
    assert props["play_on_awake"] is True
    assert props["start_delay"]["scalar"] == 0.5
    assert props["start_lifetime"]["scalar"] == 1.5
    assert props["start_size"]["scalar"] == 0.375
    assert props["start_color"]["max_color"] == [0.25, 0.5, 0.75, 1]
    assert props["time_emission_rate"]["scalar"] == 8
    assert [slot["slot"] for slot in effect["materials"]] == [0, 1, 2]
    assert effect["materials"][0]["source"]["path_id"] == "40"
    assert effect["materials"][1]["pointer"]["path_id"] == "999"
    assert "Unity PathID 999" in effect["materials"][1]["error"]
    assert effect["materials"][2]["empty"] is True
    assert "error" not in effect["materials"][2]
    assert any("Unity simulation" in reason and "seed" in reason and "birth times" in reason
               and "position, remaining lifetime, size and color" in reason for reason in effect["reasons"])

    trail = entries["Fixture Trail Effect"]
    assert trail["status"] == "HOLD"
    effect, = trail["effects"]
    assert effect["source"]["path_id"] == "23"
    assert effect["materials"][0]["source"]["path_id"] == "40"
    assert effect["source_properties"]["lifetime"] == 0.625
    assert effect["source_properties"]["emitting"] is True
    assert effect["source_properties"]["width_multiplier"] == 0.5
    assert effect["source_properties"]["color_gradient"]["color_keys"][0]["rgb"] == [0.25, 0.5, 0.75]
    assert any("Unity motion history" in reason and "timestamped emitter poses" in reason
               and "point birth times" in reason and "width and color" in reason for reason in effect["reasons"])

    world = entries["Fixture World Line Effect"]
    assert world["status"] == "HOLD"
    effect, = world["effects"]
    assert effect["source"]["path_id"] == "33"
    assert effect["source_properties"]["world_space"] is True
    assert any("world-space" in reason for reason in effect["reasons"])


def test_particle_mesh_renderer_serialized_evidence(tmp_path):
    # Unit-test only the extraction stage against our synthetic Bundle. The
    # integration tests below cover the unchanged isolated production pipeline.
    from gametoblend.unity import extract

    source = fixture(tmp_path)
    stage = tmp_path / "stage"
    stage.mkdir()
    data = extract(source.parent, stage, {"unity-native": [source.name]},
                   only="Fixture Particle Effect", index_only=True)
    entry, = data["entries"]
    assert entry["status"] == "HOLD"
    effect, = entry["effects"]
    props = effect["source_properties"]
    assert props["render_mode"] == 4
    assert props["mesh_distribution"] == 1 and props["sort_mode"] == 2
    assert props["pivot"] == [0.125, 0.25, 0.375]
    meshes = props["renderer_meshes"]
    assert [slot["slot"] for slot in meshes] == [0, 1, 2, 3]
    assert meshes[0]["source"]["path_id"] == "42"
    assert meshes[0]["weight"] == 0.75
    assert {"from": effect["source"]["id"], "link": "particle_mesh[0]", "to": meshes[0]["source"]["id"]} in entry["edges"]
    assert any("Unity simulation" in reason for reason in effect["reasons"])
    assert meshes[1]["pointer"] == {"file_id": 0, "path_id": "998"}
    assert meshes[1]["weight"] == 0.25
    assert "Unity PathID 998" in meshes[1]["error"]
    assert meshes[2]["empty"] and "error" not in meshes[2]
    assert meshes[3]["pointer"]["path_id"] == "40" and "error" in meshes[3]


@pytest.mark.parametrize("recipe", ["pack-images-v1", "pack-all-v1"])
def test_effect_line_round_trip_and_hold_report(tmp_path, recipe):
    if not blender_executable():
        pytest.skip("Blender is unavailable")
    source = fixture(tmp_path)
    old_hash = file_hash(source)
    library, index = run(source, tmp_path / "out", tmp_path / "history.db",
                         "Original serialized effect fixture", recipe=recipe, timeout=120)
    assert file_hash(source) == old_hash
    entries = {entry["name"]: entry for entry in index["entries"]}
    line = entries["Fixture Line Effect"]
    assert line["status"] == "READY", line.get("reasons")
    assert line["category"] == "VFX"
    assert {"line_width", "line_centerline", "line_color", "line_initial_visibility"} <= set(line["qa"])
    assert (library / line["file"]).is_file()
    for name in ("Fixture Particle Effect", "Fixture Trail Effect", "Fixture World Line Effect"):
        entry = entries[name]
        assert entry["status"] == "HOLD"
        report = json.loads((library / entry["report"]).read_text())
        assert report["effects"] == entry["effects"]
        assert "file" not in entry


def test_disabled_line_renderer_preserves_viewport_state(tmp_path):
    from gametoblend.isolation import worker

    source = fixture(tmp_path, line_enabled=False)
    library, index = run(source, tmp_path / "out", tmp_path / "history.db", "Original line fixture",
                         only="Fixture Line Effect")
    line, = index["entries"]
    assert line["status"] == "READY" and "static_viewport_visibility" in line["qa"]
    assert not line["effects"][0]["initially_enabled"]
    sample = 'import bpy; line, = [obj for obj in bpy.context.scene.objects if obj.type == "MESH"]; assert line.hide_render and not line.visible_get()'
    blender = blender_executable()
    log = tmp_path / "line-visibility.log"
    status = worker([blender, "-b", "--threads", "2", "--disable-autoexec", library / line["file"],
                     "--python-exit-code", "90", "--python-expr", sample], tmp_path, log, extras=(blender.parent,))
    assert status == 0, log.read_text()
