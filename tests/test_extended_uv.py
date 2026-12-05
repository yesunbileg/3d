"""Serialized Unity UV channels and packed Blender Collection round-trips."""
import json
import struct
import subprocess
from pathlib import Path

import pytest

from gametoblend.unity import extract
from tests.fixture import CAB, asset_info, bundle, filled, game_object, material, model, ptr, serialize, transform, version_tree


def authored_fixture(tmp_path, mode="extended"):
    mesh = model("Authored UV mesh")
    data = mesh["m_VertexData"]
    old = data["m_DataSize"]
    expected = {"UV0": [], "UV1": [], "UV2": []}
    if mode.startswith("packed"):
        # Unity's packed UV stream is channel-major. Each uint8 is decoded via
        # m_Start + m_Range * (n / 255); these values are exactly representable.
        count = data["m_VertexCount"]
        expected = {"UV0": [[1, 2]] * count, "UV2": [[3, 4, 5, 6]] * count, "UV7": [[7, 8, 9]] * count}
        payload = bytes(v for rows in expected.values() for row in rows for v in row)
        positions = bytes(round((v + .55) * 100) for row in struct.iter_unpack("<10f", old) for v in row[:3])
        packed_tree = next(n for n in version_tree("Mesh").m_Children if n.m_Name == "m_CompressedMesh")
        mesh["m_CompressedMesh"] = filled(packed_tree, {
            "m_Vertices": {"m_NumItems": 3 * count, "m_BitSize": 8, "m_Range": 2.55, "m_Start": -.55,
                           "m_Data": positions},
            "m_UV": {"m_NumItems": len(payload), "m_BitSize": 8, "m_Range": 255., "m_Start": 0.,
                     "m_Data": payload[:-1] if mode == "packed-truncated" else payload},
            "m_UVInfo": (5 << 0) | (7 << 8) | (6 << 28),
        })
        # Do not provide a second, ordinary UV representation.
        data["m_Channels"][4]["dimension"] = 0
        data["m_Channels"][5]["dimension"] = 0
        data["m_DataSize"] = b"".join(old[i:i + 24] for i in range(0, len(old), 40))
    else:
        dims = (1, 3, 2) if mode == "one-wide" else (4, 3, 2)
        offsets = (24, 24 + 4 * dims[0], 24 + 4 * sum(dims[:2]))
        data["m_Channels"][4].update(offset=offsets[0], dimension=dims[0])
        data["m_Channels"][5].update(offset=offsets[1], dimension=dims[1])
        data["m_Channels"].append({"stream": 0, "offset": offsets[2], "format": 0, "dimension": dims[2]})
        payload = bytearray()
        for i, row in enumerate(struct.iter_unpack("<10f", old)):
            x, y, x1, y1 = row[6:]
            z0 = float("inf") if mode == "nonfinite" and i == 0 else .375 + i / 1024
            channels = ([x, y, z0, -.625 - i / 256][:dims[0]], [x1, y1, -i / 512], [y1, x1])
            payload.extend(struct.pack(f"<{6 + sum(dims)}f", *row[:6], *(v for uv in channels for v in uv)))
            for values, points in zip(channels, expected.values(), strict=True):
                points.append(values)
        data["m_DataSize"] = bytes(payload)
    shader = filled(version_tree("Shader"))
    shader["m_ParsedForm"]["m_Name"] = "Standard"
    objects = {
        1: ("GameObject", game_object("UV Mesh", 2, 3, 4)),
        2: ("Transform", transform(1)),
        3: ("MeshFilter", {"m_GameObject": ptr(1), "m_Mesh": ptr(5)}),
        4: ("MeshRenderer", {"m_GameObject": ptr(1), "m_Enabled": True, "m_Materials": [ptr(7), ptr(7)],
                              "m_LightmapIndex": 65535, "m_LightmapIndexDynamic": 65535}),
        5: ("Mesh", mesh),
        7: ("Material", material("Fixture Standard", (.2, .8, .3, 1))),
        8: ("AssetBundle", {"m_Container": [("assets/uv.prefab", asset_info(1))]}),
        40: ("Shader", shader),
    }
    source = tmp_path / "mesh.bundle"
    source.write_bytes(bundle({CAB: (serialize(objects), 4)}))
    stage = tmp_path / "stage"
    stage.mkdir()
    result = extract(tmp_path, stage, {"unity-native": [source.name]}, selected_file=source.name)
    return next(row for row in result["entries"] if row["name"] == "UV Mesh"), stage, expected


@pytest.mark.parametrize(("mode", "channel", "reason"), [
    ("one-wide", "UV0", "1 components"),
    ("nonfinite", "UV0", "non-finite"),
    ("packed-truncated", "UV0, UV2, UV7", "truncated payload"),
])
def test_unsupported_or_nonfinite_uv_has_precise_hold(tmp_path, mode, channel, reason):
    row, _, _ = authored_fixture(tmp_path, mode)
    assert row["status"] == "HOLD", row
    assert any("Mesh PathID 5" in message and channel in message and reason in message
               for message in row["reasons"]), row


def test_packed_channel_offsets_are_cumulative(tmp_path):
    row, stage, expected = authored_fixture(tmp_path, "packed")
    assert row["status"] == "BUILD", row
    spec = json.loads((stage / row["spec"]).read_text())
    mesh, = spec["meshes"].values()
    assert mesh["uvs"] == expected


@pytest.mark.parametrize(("mode", "recipe"), [("extended", "pack-images-v1"), ("packed", "pack-all-v1")])
def test_serialized_uv_zw_survive_pack_reopen_and_asset_only_append(tmp_path, required_blender, mode, recipe):
    row, stage, expected = authored_fixture(tmp_path, mode)
    assert row["status"] == "BUILD", row
    spec = json.loads((stage / row["spec"]).read_text())
    mesh, = spec["meshes"].values()
    assert mesh["uvs"] == expected
    assert row["features"]["uv_extra_components"] == {
        mesh["id"]: {name: len(rows[0]) for name, rows in expected.items() if len(rows[0]) > 2}
    }
    expected_path = tmp_path / "expected.json"
    expected_path.write_text(json.dumps(expected))
    probe = tmp_path / "probe.py"
    probe.write_text("""
import json
import sys
from pathlib import Path
import bpy

repo, stage, specpath, expected, destination, recipe = sys.argv[sys.argv.index("--") + 1:]
sys.path.insert(0, repo)
from gametoblend.blender_worker import build, validate, verify_source_uvs
from gametoblend.common import Hold
stage, destination = Path(stage), Path(destination)
spec = json.loads((stage / specpath).read_text())
expected = json.loads(Path(expected).read_text())
catalog = "8ec20130-d3f2-5c36-b9b5-9758a3c43fdc"
build(spec, stage, destination, catalog, recipe)
checks = validate(spec, destination, catalog)
assert "uv_layers" in checks

def assert_uv(mesh):
    assert set(mesh.uv_layers.keys()) == set(expected)
    for channel, rows in expected.items():
        for actual, loop in zip(mesh.uv_layers[channel].uv, mesh.loops, strict=True):
            assert list(actual.vector) == rows[loop.vertex_index][:2]
        for column, axis in enumerate("ZW", start=2):
            uv = mesh.attributes.get(channel + "_" + axis)
            if column >= len(rows[0]):
                assert uv is None
                continue
            assert uv is not None, f"{channel}_{axis} lost despite uv_layers PASS"
            assert uv.domain == "POINT" and uv.data_type == "FLOAT"
            assert [n.value for n in uv.data] == [row[column] for row in rows]
    assert json.loads(mesh["unity_uv_dimensions"]) == {name: len(rows[0]) for name, rows in expected.items()}

mesh, = [obj.data for obj in bpy.context.scene.objects if obj.type == "MESH"]
assert_uv(mesh)
assert "source_uv_extra_components" in checks
bpy.ops.wm.read_factory_settings(use_empty=True)
with bpy.data.libraries.load(str(destination), assets_only=True, link=False) as (src, dst):
    assert len(src.collections) == 1
    dst.collections = list(src.collections)
asset, = dst.collections
bpy.context.scene.collection.children.link(asset)
mesh, = [obj.data for obj in asset.all_objects if obj.type == "MESH"]
assert_uv(mesh)
source_mesh, = spec["meshes"].values()
assert verify_source_uvs(mesh, source_mesh)
wide_name = next(name for name, points in expected.items() if len(points[0]) == 4)
extra = mesh.attributes[wide_name + "_W"]
extra.data[0].value += 1
try:
    verify_source_uvs(mesh, source_mesh)
except Hold as exc:
    assert f"{wide_name}_W values changed" in str(exc)
else:
    raise AssertionError("Source extra UV corruption received a passing QA")
print("Exact XY + ZW after reopen and asset-only Append")
""")
    result = subprocess.run(
        [str(required_blender), "--background", "--factory-startup", "--disable-autoexec", "--threads", "2",
         "--python-exit-code", "90", "--python", str(probe), "--",
         str(Path(__file__).resolve().parents[1]), str(stage), row["spec"], str(expected_path), str(tmp_path / "out.blend"), recipe],
        capture_output=True, text=True, timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Exact XY + ZW after reopen and asset-only Append" in result.stdout
