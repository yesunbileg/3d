"""Source index ranges must not be rounded or read past by the mesh decoder."""
import json
import struct

import pytest

from gametoblend.unity import extract
from tests.fixture import CAB, asset_info, bundle, filled, game_object, material, model, ptr, serialize, transform, version_tree


@pytest.mark.parametrize(
    ("mutation", "reason"),
    [
        ("valid16", None), ("valid32", None), ("short_triangle", "not a multiple of 3"),
        ("unaligned", "2-byte index offset"), ("unaligned32", "4-byte index offset"),
        ("past_end", "exceed the 180-index buffer"),
    ],
)
def test_serialized_submesh_index_ranges(tmp_path, mutation, reason):
    mesh = model("Authored range mesh")
    first = mesh["m_SubMeshes"][0]
    if mutation.endswith("32"):
        mesh["m_IndexFormat"] = 1
        mesh["m_IndexBuffer"] = b"".join(struct.pack("<I", n) for n, in struct.iter_unpack("<H", mesh["m_IndexBuffer"]))
        for submesh in mesh["m_SubMeshes"]:
            submesh["firstByte"] *= 2
    if mutation == "short_triangle":
        first["indexCount"] -= 1
    elif mutation == "unaligned":
        first["firstByte"] += 1
    elif mutation == "unaligned32":
        first["firstByte"] += 2
    elif mutation == "past_end":
        first["firstByte"] = len(mesh["m_IndexBuffer"]) - 2
    shader = filled(version_tree("Shader"))
    shader["m_ParsedForm"]["m_Name"] = "Standard"
    objects = {
        1: ("GameObject", game_object("Range Mesh", 2, 3, 4)),
        2: ("Transform", transform(1)),
        3: ("MeshFilter", {"m_GameObject": ptr(1), "m_Mesh": ptr(5)}),
        4: ("MeshRenderer", {
            "m_GameObject": ptr(1), "m_Enabled": True, "m_Materials": [ptr(7), ptr(7)],
            "m_LightmapIndex": 65535, "m_LightmapIndexDynamic": 65535,
        }),
        5: ("Mesh", mesh),
        40: ("Shader", shader),
        7: ("Material", material("Fixture Standard", (.2, .8, .3, 1))),
        8: ("AssetBundle", {"m_Container": [("assets/range.prefab", asset_info(1))]}),
    }
    source = tmp_path / "mesh.bundle"
    source.write_bytes(bundle({CAB: (serialize(objects), 4)}))
    stage = tmp_path / "stage"
    stage.mkdir()
    result = extract(tmp_path, stage, {"unity-native": [source.name]}, selected_file=source.name)
    row = next(r for r in result["entries"] if r["name"] == "Range Mesh")
    if reason is None:
        assert row["status"] == "BUILD", row.get("reasons")
        spec = json.loads((stage / row["spec"]).read_text())
        authored, = spec["meshes"].values()
        assert len(authored["vertices"]) == 120 and len(authored["faces"]) == 60
        assert authored["slots"] == [0] * 24 + [1] * 36
        assert authored["faces"][0] == [24, 25, 26]
        assert authored["faces"][24] == [0, 1, 2]
    else:
        assert row["status"] == "HOLD" and "spec" not in row, (mutation, first, row["status"], row.get("reasons"))
        print(mutation, row["status"], row["reasons"])
        assert any("Unity Mesh PathID 5 submesh 0" in r and reason in r for r in row["reasons"])
