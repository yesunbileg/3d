"""Compiled LODGroups must preserve renderer identity and export only a static preview."""
import json
import subprocess
from math import sqrt
from pathlib import Path

import pytest

from gametoblend.indexing import source_index
from gametoblend.isolation import blender_executable
from gametoblend.learning import METHODS
from gametoblend.pipeline import install_outputs, run
from gametoblend.unity import extract
from tests.fixture import CAB, asset_info, bundle, filled, game_object, material, model, ptr, serialize, transform, vec, version_tree


@pytest.fixture
def required_blender():
    """Require Blender only for the LOD tests that use it."""
    try:
        blender = blender_executable()
    except RuntimeError as exc:
        pytest.fail(f"Blender is required but was not found; set GAMETOBLEND_BLENDER: {exc}", pytrace=False)
    if blender is None:
        pytest.fail("Blender is required but was not found; set GAMETOBLEND_BLENDER.", pytrace=False)
    return blender


def lod_fixture(tmp_path):
    path = tmp_path / "lod.bundle"
    shader = filled(version_tree("Shader"))
    shader["m_ParsedForm"]["m_Name"] = "Standard"
    objects = {
        30: ("Mesh", model("Shared reference mesh")),
        40: ("Shader", shader),
        41: ("Material", material("Green", (.2, .8, .3, 1))),
        42: ("Material", material("Blue", (.1, .3, .9, 1))),
    }
    cases = {
        100: "Verified LOD",
        200: "Disabled LOD Group",
        300: "Dangling LOD Renderer",
        400: "Wrong LOD Owner",
        500: "External LOD Renderer",
        600: "Unordered LOD",
        700: "Unused Unsupported Renderer",
        800: "Mixed Mesh and Particle LOD",
        900: "LOD Particle Wrong Owner",
        1100: "Mixed Mesh and Trail LOD",
    }
    for base, name in cases.items():
        extra = [base + 90] if base == 700 else []
        group_owner = base + 10 if base == 100 else base
        root_components = [base + 2] if group_owner == base else []
        objects[base] = ("GameObject", game_object(name, base + 1, *root_components, *extra))
        root = transform(base, (3, 5, 7), children=[base + 11, base + 21, base + 31])
        root["m_LocalRotation"] = vec(0, sqrt(.5), 0, sqrt(.5))
        root["m_LocalScale"] = vec(2, 1, 1)
        objects[base + 1] = ("Transform", root)
        for offset, label, position, slots, enabled in (
            (10, "High", (1, 2, 3), [41, 42], True),
            (20, "Low", (-1, 4, 6), [42, 41], True),
            (30, "Disabled High", (0, 8, 0), [41, 42], False),
        ):
            owner, node, mesh, renderer = [base + offset + i for i in range(4)]
            lod_component = [base + 2] if owner == group_owner else []
            objects[owner] = ("GameObject", game_object(label, node, mesh, renderer, *lod_component))
            objects[node] = ("Transform", transform(owner, position, parent=base + 1))
            objects[mesh] = ("MeshFilter", {"m_GameObject": ptr(owner), "m_Mesh": ptr(30)})
            objects[renderer] = ("MeshRenderer", {
                "m_GameObject": ptr(owner), "m_Enabled": enabled,
                "m_Materials": [ptr(slot) for slot in slots], "m_LightmapIndex": 65535,
                "m_LightmapIndexDynamic": 65535,
            })
        if base in {800, 900}:
            owner = base + 20
            particle = filled(version_tree("ParticleSystem"), {
                "m_GameObject": ptr(owner), "lengthInSec": 4., "playOnAwake": True,
                "autoRandomSeed": base == 800, "randomSeed": 173, "moveWithTransform": 2,
                "moveWithCustomTransform": ptr(base + 11), "scalingMode": 1,
            })
            particle["InitialModule"]["startSpeed"].update(minMaxState=0, scalar=2.25)
            particle["InitialModule"]["gravityModifier"].update(minMaxState=0, scalar=.5)
            objects[base + 22] = ("ParticleSystem", particle)
            objects[base + 23] = ("ParticleSystemRenderer", {
                "m_GameObject": ptr(owner if base == 800 else base), "m_Enabled": True, "m_Materials": [ptr(41)],
            })
        if base == 1100:
            objects[base + 23] = ("TrailRenderer", {
                "m_GameObject": ptr(base + 20), "m_Enabled": True, "m_Materials": [ptr(41)],
                "m_Time": .625, "m_Emitting": True, "m_MinVertexDistance": .125,
                "m_SortingLayerID": 73, "m_SortingOrder": -3, "m_RendererPriority": 5,
                "m_CastShadows": 2, "m_ReceiveShadows": 1,
                "m_Parameters": filled(version_tree("LineRenderer"))["m_Parameters"] | {"shadowBias": .25},
            })
        second = {300: 9999, 500: 113}.get(base, base + 23)
        objects[base + 2] = ("LODGroup", {
            "m_GameObject": ptr(100 if base == 400 else group_owner), "m_Enabled": base != 200,
            "m_LocalReferencePoint": vec(.25, .5, .75), "m_Size": 2.,
            "m_FadeMode": 1, "m_AnimateCrossFading": True,
            "m_LODs": [
                {"screenRelativeHeight": .6, "fadeTransitionWidth": .125,
                 "renderers": [{"renderer": ptr(base + 33)}, {"renderer": ptr(base + 13)}]},
                {"screenRelativeHeight": .8 if base == 600 else .2, "fadeTransitionWidth": .25,
                 "renderers": [{"renderer": ptr(second)}, {"renderer": ptr()}]},
            ],
        })
        if extra:
            objects[extra[0]] = ("SpriteRenderer", {"m_GameObject": ptr(base)})
    objects[1000] = ("AssetBundle", {
        "m_Container": [(f"assets/{name}.prefab", asset_info(base)) for base, name in cases.items()],
    })
    path.write_bytes(bundle({CAB: (serialize(objects), 4)}))
    return path


@pytest.mark.parametrize("index_only", [True, False], ids=["index", "export"])
def test_effect_lod_holds_but_preserves_source_links(tmp_path, index_only):
    source = lod_fixture(tmp_path)
    stage = tmp_path / "stage"
    stage.mkdir()
    result = extract(tmp_path, stage, {"unity-native": [source.name]}, selected_file=source.name, index_only=index_only)
    rows = {row["name"]: row for row in result["entries"]}
    mixed = rows["Mixed Mesh and Particle LOD"]
    assert mixed["status"] == "HOLD"
    assert "spec" not in mixed
    assert not mixed.get("preview_reasons")
    group, = mixed["lod_groups"]
    assert group["source"]["path_id"] == "802" and group["owner"]["path_id"] == "800"
    assert [level["screen_relative_height"] for level in group["levels"]] == pytest.approx([.6, .2])
    deps = mixed["dependencies"]
    effect_id, = group["effect_renderer_ids"]
    assert deps[effect_id]["path_id"] == "823" and deps[effect_id]["class"] == "ParticleSystemRenderer"
    assert [level["renderer_pointers"] for level in group["levels"]] == [
        [[0, "833"], [0, "813"]], [[0, "823"], [0, "0"]],
    ]
    assert group["levels"][1]["renderer_ids"] == [effect_id, None]
    edges = {(deps[edge["from"]]["path_id"], edge["link"], deps[edge["to"]]["path_id"]) for edge in mixed["edges"]}
    assert {("802", "lod[1].renderer[0]", "823"), ("823", "particle_system", "822")} <= edges
    assert any("ParticleSystemRenderer PathID 823" in reason and "LODGroup PathID 802" in reason
               for reason in mixed["reasons"])
    assert any("Unity simulation for ParticleSystem PathID 822" in reason for reason in mixed["reasons"])
    particle_fx, = mixed["effects"]
    assert particle_fx["source_properties"]["serialized_simulation"] == {
        "auto_random_seed": True, "random_seed": 173, "move_with_transform": 2,
        "custom_transform_pointer": [0, "811"], "scaling_mode": 1,
    }
    assert particle_fx["source_properties"]["start_speed"] == {"mode": 0, "scalar": 2.25}
    assert particle_fx["source_properties"]["gravity_modifier"] == {"mode": 0, "scalar": .5}
    trail = rows["Mixed Mesh and Trail LOD"]
    assert trail["status"] == "HOLD" and "spec" not in trail
    trail_group, = trail["lod_groups"]
    trail_id, = trail_group["effect_renderer_ids"]
    assert trail["dependencies"][trail_id]["class"] == "TrailRenderer"
    assert trail["dependencies"][trail_id]["path_id"] == "1123"
    assert trail_group["levels"][1]["renderer_pointers"] == [[0, "1123"], [0, "0"]]
    assert any("LODGroup PathID 1102" in reason and "LOD-controlled effect playback is unsupported" in reason
               for reason in trail["reasons"])
    trail_fx, = trail["effects"]
    assert trail_fx["source_properties"]["lifetime"] == .625
    emitter = trail_fx["source_emitter"]
    assert emitter["transform"]["path_id"] == "1121"
    assert emitter["parent_transform"]["path_id"] == "1101"
    assert emitter["position"] == [-1, 4, 6]
    assert emitter["rotation_xyzw"] == [0, 0, 0, 1] and emitter["scale"] == [1, 1, 1]
    assert trail_fx["source_renderer_settings"] == {
        "sorting_layer_id": 73, "sorting_order": -3, "render_priority": 5,
        "cast_shadows_mode": 2, "receive_shadows": 1, "shadow_bias": .25,
    }
    wrong = rows["LOD Particle Wrong Owner"]
    assert wrong["status"] == "HOLD" and "lod_groups" not in wrong
    assert any("PathID 923 declares GameObject PathID 900" in reason for reason in wrong["reasons"])

    assert rows["Verified LOD"]["status"] == ("SOURCE_PASS" if index_only else "BUILD")
    if not index_only:
        final = tmp_path / "library"
        (final / "HOLD").mkdir(parents=True)
        install_outputs([mixed, trail], final, stage)
        for held in (mixed, trail):
            assert json.loads((final / held["report"]).read_text()) == held
        assert not list(final.rglob("*.blend"))


def test_compiled_lod_source_provenance_and_hold(tmp_path):
    source = lod_fixture(tmp_path)
    rows = {entry["name"]: entry for entry in source_index(source)["entries"]}
    verified = rows["Verified LOD"]
    assert verified["status"] == "SOURCE_PASS", (
        f"lod.bundle GameObject PathID 100 LODGroup 102 expected SOURCE_PASS, actual {verified.get('reasons')}"
    )
    group, = verified["lod_groups"]
    assert group["source"]["path_id"] == "102"
    assert group["owner"]["path_id"] == "110"
    assert group["local_reference_point"] == [.25, .5, .75]
    assert group["size"] == 2
    assert group["enabled"] and group["fade_mode"] == 1 and group["animate_cross_fading"]
    assert not rows["Disabled LOD Group"]["lod_groups"][0]["enabled"]
    levels = group["levels"]
    assert [level["screen_relative_height"] for level in levels] == pytest.approx([.6, .2])
    assert [level["fade_transition_width"] for level in levels] == [.125, .25]
    assert [level["renderer_pointers"] for level in levels] == [
        [[0, "133"], [0, "113"]], [[0, "123"], [0, "0"]],
    ]
    paths = [[verified["dependencies"][uid]["path_id"] if uid is not None else None
              for uid in level["renderer_ids"]] for level in levels]
    assert paths == [["133", "113"], ["123", None]]
    assert any("Unity camera" in reason for reason in verified["preview_reasons"])
    for name, details in {
        "Dangling LOD Renderer": ("LODGroup PathID 302", "PathID 9999"),
        "Wrong LOD Owner": ("LODGroup PathID 402", "belongs to GameObject PathID 400"),
        "External LOD Renderer": ("LODGroup PathID 502", "PathID 113", "outside"),
        "Unordered LOD": ("LODGroup PathID 602", "threshold", "0.8"),
        "Unused Unsupported Renderer": ("SpriteRenderer",),
    }.items():
        row = rows[name]
        reason = "\n".join(row.get("reasons", []))
        assert row["status"] == "HOLD" and all(detail in reason for detail in details), (name, row["status"], reason)


@pytest.mark.parametrize("recipe", list(METHODS))
def test_compiled_lod_preview_reopen_and_append(tmp_path, recipe, required_blender):
    source = lod_fixture(tmp_path)
    library, index = run(source, tmp_path / "out", tmp_path / "history.sqlite",
                         "Original procedural compiled LOD fixture", recipe=recipe)
    rows = {entry["name"]: entry for entry in index["entries"]}
    for name in ("Verified LOD", "Disabled LOD Group"):
        row = rows[name]
        assert row["status"] == "PREVIEW", (name, row.get("reasons"))
        assert {"lod_source_metadata", "lod_static_visibility", "preview_center"} <= set(row["qa"])
        assert (library / row["file"]).is_file()
    check_round_trip(tmp_path, required_blender, {name: library / rows[name]["file"]
                                for name in ("Verified LOD", "Disabled LOD Group")})


@pytest.mark.parametrize("recipe", list(METHODS))
def test_synthetic_lod_worker_round_trip(tmp_path, recipe, required_blender):
    """Call only the Blender worker with our generated fixture, not user assets."""
    source = lod_fixture(tmp_path)
    stage = tmp_path / "worker"
    (stage / "candidates").mkdir(parents=True)
    rows = extract(tmp_path, stage, {"unity-native": [source.name]},
                   selected_file=source.name)["entries"]
    controls = {row["name"]: row for row in rows if row["name"] in
                {"Verified LOD", "Disabled LOD Group"}}
    assert len(controls) == 2 and all(r["status"] == "BUILD" for r in controls.values())
    for row in rows:
        if row["name"] in {"Mixed Mesh and Particle LOD", "Mixed Mesh and Trail LOD"}:
            assert row["status"] == "HOLD" and "spec" not in row
    jobs = [{"id": row["id"], "spec": row["spec"], "recipe": recipe,
             "catalog": "cc09e47e-7ae1-4a2c-a6f7-dde4d871a3cc"}
            for row in controls.values()]
    (stage / "jobs.json").write_text(json.dumps(jobs))
    worker = Path(__file__).resolve().parents[1] / "gametoblend" / "blender_worker.py"
    result = subprocess.run(
        [required_blender, "--background", "--threads", "2", "--factory-startup",
         "--disable-autoexec", "--python-exit-code", "90", "--python", str(worker),
         "--", str(stage), "jobs.json", "outcomes.json"],
        capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    outcomes = {r["id"]: r for r in json.loads((stage / "outcomes.json").read_text())}
    assert set(outcomes) == {row["id"] for row in controls.values()}
    for row in outcomes.values():
        assert "error" not in row, row
        assert {"lod_source_metadata", "lod_static_visibility", "preview_center"} <= set(row["checks"])
        assert (stage / row["preview"]).is_file()
    check_round_trip(tmp_path, required_blender, {name: stage / outcomes[row["id"]]["file"]
                                for name, row in controls.items()})


def check_round_trip(tmp_path, blender, files):
    sample = tmp_path / "inspect_lod.py"
    sample.write_text(r"""
import json
import bpy
import sys
from mathutils import Vector

mode, path, name = sys.argv[sys.argv.index("--") + 1:]
if mode == "append":
    bpy.ops.wm.read_factory_settings(use_empty=True)
    with bpy.data.libraries.load(path, link=False, assets_only=True) as (source, target):
        assert name in source.collections
        target.collections = [name]
    collection, = target.collections
    bpy.context.scene.collection.children.link(collection)
else:
    bpy.ops.wm.open_mainfile(filepath=path, use_scripts=False)
    collection = bpy.data.collections[name]
assert collection.asset_data and "Static LOD preview" in collection.asset_data.tags.keys()
graph = json.loads(collection["unity_source_graph"])
group, = json.loads(collection["unity_lod_groups"])
deps = graph["dependencies"]
assert group["enabled"] == (name == "Verified LOD")
base = 100 if group["enabled"] else 200
assert group["source"]["path_id"] == str(base + 2)
assert deps[group["transform"]]["path_id"] == str(base + (11 if group["enabled"] else 1))
assert [
    [deps[uid]["path_id"] if uid else None for uid in level["renderer_ids"]]
    for level in group["levels"]
] == [[str(base + 33), str(base + 13)], [str(base + 23), None]]
assert [round(level["screen_relative_height"], 6) for level in group["levels"]] == [.6, .2]
bpy.context.scene.frame_set(1)
bpy.context.view_layer.update()
carriers = {o["unity_name"]: o for o in collection.objects if o.get("unity_game_object")}
root = carriers[name]
assert root.parent is None and tuple(root.matrix_world.translation) == (3, 7, 5)
assert tuple(root.scale) == (2, 1, 1)

def close(actual, expected):
    return (Vector(actual) - Vector(expected)).length < 1e-5

renderers = {obj.parent["unity_name"]: obj for obj in collection.objects if obj.get("unity_role") == "renderer"}
assert set(renderers) == {"High", "Low", "Disabled High"}
assert len({obj.data["unity_id"] for obj in renderers.values()}) == 1
assert len({obj.data for obj in renderers.values()}) == 3
for child, render, local, world, visible, materials in (
    ("High", 13, (1, 3, 2), (6, 5, 7), True, ["Green", "Blue"]),
    ("Low", 23, (-1, 6, 4), (9, 9, 9), not group["enabled"], ["Blue", "Green"]),
    ("Disabled High", 33, (0, 0, 8), (3, 7, 13), False, ["Green", "Blue"]),
):
    node, obj = carriers[child], renderers[child]
    label = f"lod.bundle PathID {base+2}, renderer {base+render}, {mode}, frame 1"
    assert node.parent == root and obj.parent == node, label
    assert deps[obj["unity_id"]]["path_id"] == str(base + render), label
    assert obj["unity_renderer_enabled"] == (child != "Disabled High"), label
    assert obj.visible_get() == visible and obj.hide_render != visible, (label, visible, obj.visible_get(), obj.hide_render)
    assert close(node.location, local) and close(node.matrix_world.translation, world), label
    assert tuple(obj.location) == (0, 0, 0), label
    assert len(obj.data.vertices) == 120 and len(obj.data.polygons) == 60, label
    assert [m["unity_name"] for m in obj.data.materials] == materials, label
    assert list(obj.data.uv_layers.keys()) == ["UV0", "UV1"], label
    for uv, factor in zip(obj.data.uv_layers, (1, .5), strict=True):
        for loop, point in zip(obj.data.loops, uv.data, strict=True):
            expected = ((0, 0), (1, 0), (1, 1), (0, 1))[loop.vertex_index % 4]
            assert close(point.uv, [value * factor for value in expected]), label
    print(label, "viewport", obj.visible_get(), "expected", visible, "world pivot", tuple(node.matrix_world.translation),
          "expected", world, "vertices", len(obj.data.vertices), "materials", materials)
if mode == "reopen":
    coords = [obj.matrix_world @ Vector(point) for obj in renderers.values() if obj.visible_get()
              for point in obj.bound_box]
    center = tuple((min(point[i] for point in coords) + max(point[i] for point in coords)) * .5 for i in range(3))
    views = [space.spaces.active.region_3d.view_location for screen in bpy.data.screens
             for space in screen.areas if space.type == "VIEW_3D"]
    assert views and all(close(view, center) for view in views), (center, [tuple(view) for view in views])
    assert not close(root.matrix_world.translation, center)
    print("Saved viewport center", center, "differs from Unity pivot", tuple(root.matrix_world.translation))
print("LOD round-trip PASS", mode, name)
""")
    for name, path in files.items():
        for mode in ("reopen", "append"):
            result = subprocess.run(
                [blender, "--background", "--threads", "2", "--factory-startup", "--disable-autoexec",
                 "--python-exit-code", "90", "--python", str(sample), "--", mode, str(path), name],
                capture_output=True, text=True, timeout=90,
            )
            assert result.returncode == 0, result.stdout + result.stderr
