"""Build an original small UnityFS regression fixture without the Unity Editor."""
import argparse
import io
import math
import struct
import wave
from pathlib import Path

from UnityPy.enums import ClassIDType
from UnityPy.enums.BundleFile import ArchiveFlagsOld
from UnityPy.files import BundleFile
from UnityPy.helpers.Tpk import get_typetree_node
from UnityPy.helpers.TypeTreeHelper import FUNCTION_WRITE_MAP, write_typetree
from UnityPy.helpers.UnityVersion import UnityVersion
from UnityPy.streams import EndianBinaryReader, EndianBinaryWriter


VERSION = "2021.3.0f1"
CAB = "CAB-0c9f696b740b4429b91b24e2568e73fc"
MATERIAL_CAB = "CAB-fe58ef365ef2492eb503cc11880f79db"
RES = CAB + ".resS"


def ptr(path=0, file=0):
    return {"m_FileID": file, "m_PathID": path}


def vec(*items):
    return dict(zip("xyzw", items))


def filled(node, overrides=None):
    if node.m_Type == "string":
        return ""
    if node.m_Type == "TypelessData":
        return b""
    if node.m_Type in FUNCTION_WRITE_MAP:
        return 0
    if node.m_Children and node.m_Children[0].m_Type == "Array":
        return []
    overrides = overrides or {}
    return {child.m_Name: filled(child) if child.m_Name not in overrides else overrides[child.m_Name]
            for child in node.m_Children}


def version_tree(kind):
    return get_typetree_node(ClassIDType[kind].value, UnityVersion.from_str(VERSION))


def record(kind, properties):
    writer = EndianBinaryWriter(endian="<")
    tree = version_tree(kind)
    write_typetree(filled(tree, properties), tree, writer)
    return writer.bytes


def serialize(objects, externals=()):
    kinds = list(dict.fromkeys(kind for kind, _ in objects.values()))
    meta = EndianBinaryWriter(endian="<")
    data = EndianBinaryWriter(endian="<")
    meta.write_string_to_null(VERSION)
    meta.write_int(19)  # Standalone Linux
    meta.write_boolean(True)
    format_version = 22
    meta.write_int(len(kinds))
    for kind in kinds:
        meta.write_int(int(ClassIDType[kind]))
        meta.write_boolean(False)
        meta.write_short(-1)
        meta.write(bytes(16))
        tree = version_tree(kind)
        for node in tree.traverse():
            node.m_TypeFlags = node.m_TypeFlags or int(node.m_Type == "Array")
            node.m_RefTypeHash = node.m_RefTypeHash or 0
        tree.dump_blob(meta, format_version)
        meta.write_int(0)  # Type dependencies
    meta.write_int(len(objects))
    for path_id, (kind, fields) in sorted(objects.items()):
        payload = record(kind, fields)
        meta.align_stream()
        meta.write_long(path_id)
        meta.write_long(data.Position)
        meta.write_u_int(len(payload))
        meta.write_int(kinds.index(kind))
        data.write(payload)
        data.align_stream(8)
    meta.write_int(0)  # Script types
    meta.write_int(len(externals))
    for name in externals:
        meta.write_string_to_null("")
        meta.write(bytes(16))
        meta.write_int(0)
        meta.write_string_to_null(name)
    meta.write_int(0)  # Reference types
    meta.write_string_to_null("")
    header = EndianBinaryWriter(endian=">")
    header.write_u_int_array([0, 0, format_version, 0])
    header.write(bytes(4))
    header.write_u_int(meta.Length)
    offset = ((48 + meta.Length + 15) // 16) * 16
    header.write_long(offset + data.Length)
    header.write_long(offset)
    header.write_long(0)
    header.write(meta.bytes)
    header.align_stream(16)
    assert header.Position == offset
    header.write(data.bytes)
    return header.bytes


def bundle(files, packer="lz4"):
    result = BundleFile.__new__(BundleFile)
    result.signature = "UnityFS"
    result.version, result.version_player, result.version_engine = 7, "5.x.x", VERSION
    result.dataflags = ArchiveFlagsOld(64)
    result._uses_block_alignment = True
    result.files = {}
    for name, (payload, flags) in files.items():
        stream = EndianBinaryReader(payload)
        stream.flags = flags
        result.files[name] = stream
    return result.save(packer)


def aabb(x=0.5, y=1.0, z=0.35):
    return {"m_Center": vec(0, y, 0), "m_Extent": vec(x, y, z)}


def vertex_channel(offset, dimension, fmt=0):
    return {"stream": 0, "offset": offset, "format": fmt, "dimension": dimension}


def model(name, skinned=False):
    vertices = []
    normals = []
    uvs = []
    materials = []
    def panel(center, side, up, normal, material):
        for u, v in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
            vertices.append([c + u * x + v * y for c, x, y in zip(center, side, up, strict=True)])
            normals.append(normal)
            uvs.append(((u + 1) / 2, (v + 1) / 2))
        off = len(vertices) - 4
        materials.append((material, [off, off + 1, off + 2, off, off + 2, off + 3]))

    def box(x, bottom, height, z, material):
        mid = bottom + height / 2
        h = height / 2
        panel((0, mid, z), (x, 0, 0), (0, h, 0), (0, 0, 1), material)
        panel((0, mid, -z), (-x, 0, 0), (0, h, 0), (0, 0, -1), material)
        panel((x, mid, 0), (0, 0, -z), (0, h, 0), (1, 0, 0), material)
        panel((-x, mid, 0), (0, 0, z), (0, h, 0), (-1, 0, 0), material)
        panel((0, bottom + height, 0), (x, 0, 0), (0, 0, -z), (0, 1, 0), material)
        panel((0, bottom, 0), (x, 0, 0), (0, 0, z), (0, -1, 0), material)

    box(0.52, 0, 0.26, 0.36, 1)
    box(0.35, 0.26, 0.88, 0.25, 0)
    box(0.51, 1.14, 0.24, 0.33, 0)
    box(0.07, 1.38, 0.46, 0.07, 1)
    box(0.13, 1.84, 0.16, 0.13, 1)
    channels = [vertex_channel(0, 3), vertex_channel(12, 3), vertex_channel(0, 0), vertex_channel(0, 0),
                vertex_channel(24, 2), vertex_channel(32, 2)]
    if skinned:
        channels += [vertex_channel(0, 0)] * 6
        channels += [vertex_channel(40, 4), vertex_channel(56, 4, 10)]

    indices, submeshes, blob = [], [], bytearray()
    bounds = aabb(0.52, 1, 0.36)
    for slot in range(2):
        faces = [vertex for material, group in materials if material == slot for vertex in group]
        base = min(faces)
        submeshes.append({
            "firstByte": len(indices) * 2, "indexCount": len(faces), "topology": 0, "baseVertex": base,
            "firstVertex": base, "vertexCount": max(faces) + 1 - base, "localAABB": bounds,
        })
        indices.extend(vertex - base for vertex in faces)
    for vertex, normal, uv in zip(vertices, normals, uvs, strict=True):
        blob.extend(struct.pack("<10f", *vertex, *normal, *uv, uv[0] / 2, uv[1] / 2))
        if skinned:
            weight = 0.0 if vertex[1] < 0.25 else 0.45 if vertex[1] < 1.1 else 1.0
            blob.extend(struct.pack("<4f4I", 1 - weight, weight, 0, 0, 0, 1, 0, 0))

    def matrix(y):
        return {f"e{row}{column}": 1 if row == column else y if (row, column) == (1, 3) else 0
                for row in range(4) for column in range(4)}

    fields = {
        "m_Name": name, "m_SubMeshes": submeshes, "m_LocalAABB": bounds,
        "m_VertexData": {"m_VertexCount": len(vertices), "m_Channels": channels, "m_DataSize": bytes(blob)},
        "m_BindPose": [matrix(0), matrix(-0.85)] if skinned else [],
        "m_IndexBuffer": struct.pack(f"<{len(indices)}H", *indices),
    }
    return fields


def transform(gid, position=(0, 0, 0), parent=0, children=()):
    return {"m_GameObject": ptr(gid), "m_LocalRotation": vec(0, 0, 0, 1), "m_LocalPosition": vec(*position),
            "m_LocalScale": vec(1, 1, 1), "m_Father": ptr(parent), "m_Children": [ptr(i) for i in children]}


def game_object(name, *components):
    return {"m_Name": name, "m_Component": [{"component": ptr(item)} for item in components], "m_IsActive": True}


def asset_info(path_id):
    return {"preloadIndex": 0, "preloadSize": 0, "asset": ptr(path_id)}


def material(name, tint, *, texture=0, file=0):
    return {
        "m_Name": name, "m_Shader": ptr(40), "m_CustomRenderQueue": -1,
        "m_SavedProperties": {
            "m_TexEnvs": [("_MainTex", {"m_Texture": ptr(texture, file), "m_Scale": vec(1, 1), "m_Offset": vec(0, 0)})],
            "m_Floats": [("_Metallic", 0.1), ("_Glossiness", 0.35)], "m_Ints": [],
            "m_Colors": [("_Color", dict(zip("rgba", tint, strict=True)))],
        },
    }


def tone():
    result = io.BytesIO()
    with wave.open(result, "wb") as wav:
        wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        wav.writeframes(b"".join(
            struct.pack("<h", int(math.sin(2 * math.pi * 440 * sample / 8000) * 3300 * (1 - sample / 1600)))
            for sample in range(1600)
        ))
    return result.getvalue()


def make_fixture(path, shader_name="Standard", *, packed_pbr=False, cutout=False, hidden_child=False, hdr=False,
                 extra_maps=False, legacy_rotation=False, wrap_mode=1, component_reuse=False):
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    shader_tree = version_tree("Shader")
    shader = filled(shader_tree)
    shader["m_ParsedForm"]["m_Name"] = shader_name
    clip = filled(version_tree("AnimationClip"))
    curve = {
        "m_Curve": [
            {"time": t, "value": vec(0, y, 0), "inSlope": vec(0, slope, 0), "outSlope": vec(0, slope, 0),
             "weightedMode": 0, "inWeight": vec(0, 0, 0), "outWeight": vec(0, 0, 0)}
            for t, y, slope in [(0.0, 0.85, 0.0), (0.6, 1.15, -0.12), (1.0, 0.95, 0.0)]
        ],
        "m_PreInfinity": 2, "m_PostInfinity": 2, "m_RotationOrder": 4,
    }
    clip.update(m_Name="Lift Signal", m_Legacy=True, m_SampleRate=30, m_WrapMode=wrap_mode,
                m_PositionCurves=[{"curve": curve, "path": "Stand/Slider"}])
    if legacy_rotation:
        # Unit source quaternions in Unity XYZW order; zero-slope Hermite samples.
        def xyzw(x,y,z,w):
            return dict(zip("xyzw", (x,y,z,w), strict=True))
        q = math.sqrt(.5)
        clip["m_RotationCurves"] = [{
            "path": "Stand/Slider",
            "curve": {"m_Curve": [
                {"time": t, "value": xyzw(*rotation),
                 "inSlope": xyzw(0,0,0,0), "outSlope": xyzw(0,0,0,0),
                 "weightedMode": 0, "inWeight": xyzw(0,0,0,0), "outWeight": xyzw(0,0,0,0)}
                for t, rotation in [(0., (0,0,0,1)), (.5, (0,q,0,q)), (1., (0,1,0,0))]
            ], "m_PreInfinity": 2, "m_PostInfinity": 2, "m_RotationOrder": 4}
        }]
        if legacy_rotation == "sign_jump":
            clip["m_RotationCurves"][0]["curve"]["m_Curve"][-1]["value"] = xyzw(0,-1,0,0)
    rtree = version_tree("MeshRenderer")
    renderer = filled(rtree, {"m_Enabled": True, "m_Materials": [ptr(41), ptr(42)]})
    common_render = {
        "m_Enabled": True, "m_Materials": [ptr(41), ptr(42)],
        "m_LightmapIndex": 65535, "m_LightmapIndexDynamic": 65535,
    }
    payload = tone()
    audio = {
        "m_Name": "Signal Tone", "m_Channels": 1, "m_Frequency": 8000,
        "m_BitsPerSample": 16, "m_Length": 0.2,
        "m_Resource": {"m_Source": RES, "m_Offset": 0, "m_Size": len(payload)},
    }
    colors = ((235, 146, 36, 255), (22, 58, 76, 192 if cutout else 255),
              (242, 220, 153, 255), (55, 146, 165, 128 if cutout else 255))
    pixels = bytes(v for y in range(32) for x in range(32) for v in colors[((x // 8 + 2 * (y // 8)) % 4)])
    texture_settings = {
        "m_FilterMode": 0, "m_Aniso": 1, "m_MipBias": 0,
        "m_WrapU": 0, "m_WrapV": 0, "m_WrapW": 0,
    }
    texture = {
        "m_Name": "Beacon Panels", "m_Width": 32, "m_Height": 32,
        "m_CompleteImageSize": len(pixels), "m_TextureFormat": 4, "m_MipCount": 1,
        "m_ImageCount": 1, "m_TextureDimension": 2, "m_TextureSettings": texture_settings,
        "m_ColorSpace": 1, "image data": bytes(),
        "m_StreamData": {"offset": len(payload), "size": len(pixels), "path": RES},
    }
    objects = {
        1: ("GameObject", game_object("Survey Beacon", 2, 3, 4)),
        2: ("Transform", transform(1, (0.35, 0, -0.2))),
        3: ("MeshFilter", {"m_GameObject": ptr(1), "m_Mesh": ptr(5)}),
        4: ("MeshRenderer", renderer | common_render | {"m_GameObject": ptr(1)}),
        5: ("Mesh", model("Beacon Body")),
        10: ("GameObject", game_object("Calibration Beacon", 11, 12, 13)),
        11: ("Transform", transform(10, (-0.3, 0.15, 0.25), children=[16])),
        12: ("SkinnedMeshRenderer", {
            **common_render, "m_GameObject": ptr(10), "m_Mesh": ptr(14), "m_RootBone": ptr(16),
            "m_Bones": [ptr(16), ptr(18)], "m_AABB": aabb(),
        }),
        13: ("Animation", {"m_GameObject": ptr(10), "m_Enabled": 1, "m_Animation": ptr(19), "m_Animations": [ptr(19)]}),
        14: ("Mesh", model("Calibration Body", skinned=True)),
        15: ("GameObject", game_object("Stand", 16)),
        16: ("Transform", transform(15, parent=11, children=[18])),
        17: ("GameObject", game_object("Slider", 18)),
        18: ("Transform", transform(17, (0, 0.85, 0), parent=16)),
        19: ("AnimationClip", clip),
        22: ("GameObject", game_object("Incomplete Beacon", 23, 24, 25)),
        23: ("Transform", transform(22)),
        24: ("MeshFilter", {"m_GameObject": ptr(22), "m_Mesh": ptr(5)}),
        25: ("MeshRenderer", renderer | common_render | {"m_GameObject": ptr(22), "m_Materials": [ptr(43), ptr(42)]}),
        40: ("Shader", shader),
        41: ("Material", material("Panel Finish", (0.9, 0.96, 1, 1), texture=100, file=1)),
        42: ("Material", material("Slate Finish", (0.042, 0.19, 0.23, 1))),
        43: ("Material", material("Missing Panel Finish", (1, 1, 1, 1), texture=999)),
        50: ("AudioClip", audio),
        51: ("AudioClip", audio | {"m_Name": "Signal Tone Alias"}),
        200: ("AssetBundle", {
            "m_Name": "gametoblend-demo", "m_AssetBundleName": "gametoblend-demo",
            "m_Container": [
                ("assets/objects/survey-beacon.prefab", asset_info(1)),
                ("assets/objects/calibration-beacon.prefab", asset_info(10)),
                ("assets/objects/incomplete-beacon.prefab", asset_info(22)),
            ],
        }),
    }
    images = {100: ("Texture2D", texture)}
    if shader_name in {"Custom/Standalone/WzCoreWar", "Custom/Standalone/WzCoreWarNoFog"}:
        parsed = next(node for node in shader_tree.m_Children if node.m_Name == "m_ParsedForm")
        info = next(node for node in parsed.m_Children if node.m_Name == "m_PropInfo")
        prop = info.m_Children[0].m_Children[0].m_Children[1]
        shader["m_ParsedForm"]["m_PropInfo"]["m_Props"] = [
            filled(prop, {"m_Name": name, "m_Type": kind})
            for name, kind in (("_MainTex", 4), ("_StandaloneColor", 0), ("_EmissivieTexture", 4),
                               ("_EmisColor", 0), ("_EmissiveIntensity", 3))
        ]
        panel = objects[41][1]
        panel["m_ValidKeywords"] = ["_EMISSION"]
        properties = panel["m_SavedProperties"]
        properties["m_Colors"] += [
            ("_StandaloneColor", dict(zip("rgba", (.375, .5, .625, 1), strict=True))),
            ("_EmisColor", dict(zip("rgba", (.5, .75, 1, 1), strict=True))),
            ("_EmissionColor", dict(zip("rgba", (0, 0, 0, 0), strict=True))),
        ]
        properties["m_Floats"].append(("_EmissiveIntensity", 1.75))
        properties["m_TexEnvs"].append(
            ("_EmissivieTexture", {"m_Texture": ptr(104, 1), "m_Scale": vec(2, 3), "m_Offset": vec(.125, .25)})
        )
        slate = objects[42][1]["m_SavedProperties"]
        slate["m_Colors"].append(("_StandaloneColor", slate["m_Colors"][0][1].copy()))
        images[104] = ("Texture2D", texture | {
            "m_Name": "Panel Emission", "image data": bytes((16, 48, 80, 255)) * (32 * 32),
            "m_StreamData": {"offset": 0, "size": 0, "path": ""},
        })
    if extra_maps:
        slots = objects[41][1]["m_SavedProperties"]["m_TexEnvs"]
        slots.extend([
            ("_BumpMap", {"m_Texture": ptr(102, 1), "m_Scale": vec(2, 3), "m_Offset": vec(.1, .2)}),
            ("_CustomMask", {"m_Texture": ptr(103, 1), "m_Scale": vec(1, 1), "m_Offset": vec(0, 0)}),
            ("_MissingAux", {"m_Texture": ptr(999, 1), "m_Scale": vec(1, 1), "m_Offset": vec(0, 0)}),
        ])
        for pid, label, rgba in [(102, "Panel Normal Payload", (128, 160, 255, 75)),
                                 (103, "Panel Mask Payload", (24, 63, 108, 191))]:
            data = bytes(rgba) * (32 * 32)
            images[pid] = ("Texture2D", texture | {
                "m_Name": label, "m_ColorSpace": 0, "image data": data,
                "m_StreamData": {"offset": 0, "size": 0, "path": ""},
            })
    if hdr:
        bottom = struct.pack("<4e", 1.25, 0.5, -0.25, 0.5) * (32 * 16)
        top = struct.pack("<4e", 3, 0.125, 0.75, 1) * (32 * 16)
        images[100] = ("Texture2D", texture | {
            "m_ColorSpace": 0, "m_TextureFormat": 17, "m_CompleteImageSize": len(bottom + top),
            "image data": bottom + top, "m_StreamData": {"offset": 0, "size": 0, "path": ""},
        })
    if cutout:
        panel = objects[41][1]
        panel["m_CustomRenderQueue"] = 2450
        panel["m_ValidKeywords"] = ["_ALPHATEST_ON"]
        properties = panel["m_SavedProperties"]
        properties["m_Floats"] += [("_Mode", 1), ("_Cutoff", 0.4), ("_SrcBlend", 1),
                                   ("_DstBlend", 0), ("_ZWrite", 1)]
        properties["m_Colors"][0][1]["a"] = 0.5
    if hidden_child:
        objects[2][1]["m_Children"] = [ptr(61), ptr(65)]
        objects.update({
            60: ("GameObject", game_object("Hidden Beacon", 61, 62, 63)),
            61: ("Transform", transform(60, (60, 0, 0), parent=2)),
            64: ("GameObject", game_object("Inactive Parent", 65) | {"m_IsActive": False}),
            65: ("Transform", transform(64, (30, 0, 0), parent=2, children=[67])),
            66: ("GameObject", game_object("Inherited Hidden Beacon", 67, 68, 69)),
            67: ("Transform", transform(66, (5, 0, 0), parent=65)),
            68: ("MeshFilter", {"m_GameObject": ptr(66), "m_Mesh": ptr(5)}),
            69: ("MeshRenderer", renderer | common_render | {"m_GameObject": ptr(66), "m_Enabled": True}),
            62: ("MeshFilter", {"m_GameObject": ptr(60), "m_Mesh": ptr(5)}),
            63: ("MeshRenderer", renderer | common_render | {"m_GameObject": ptr(60), "m_Enabled": False}),
        })
    if packed_pbr:
        panel = objects[41][1]
        panel["m_ValidKeywords"] = ["_METALLICGLOSSMAP"]
        panel["m_SavedProperties"]["m_Floats"].append(("_GlossMapScale", 0.35))
        panel["m_SavedProperties"]["m_TexEnvs"].append(("_MetallicGlossMap", {
            "m_Texture": ptr(101, 1), "m_Scale": vec(0.25, 0.25), "m_Offset": vec(0.1, 0.2),
        }))
        images[101] = ("Texture2D", texture | {"m_ColorSpace": 0, "m_Name": "Metal", "image data": bytes((128, 0, 0, 192)) * 1024,
                                            "m_StreamData": {"offset": 0, "size": 0, "path": ""}})
    if component_reuse:
        mesh = objects[5][1]
        mesh["m_IndexBuffer"] = struct.pack("<7H", 0, 1, 3, 2, 4, 5, 6)
        mesh["m_SubMeshes"][0].update(firstByte=0, indexCount=4, topology=1, baseVertex=0)
        mesh["m_SubMeshes"][1].update(firstByte=8, indexCount=3, topology=0, baseVertex=0)
        objects.update({
            301: ("GameObject", game_object("Wrong Renderer Owner", 302, 303, 4)),
            302: ("Transform", transform(301, (3, 0, 0))),
            303: ("MeshFilter", {"m_GameObject": ptr(301), "m_Mesh": ptr(5)}),
            310: ("GameObject", game_object("Legal Shared Mesh", 311, 312, 313)),
            311: ("Transform", transform(310, (6, 0, 0))),
            312: ("MeshFilter", {"m_GameObject": ptr(310), "m_Mesh": ptr(5)}),
            313: ("MeshRenderer", objects[4][1] | {"m_GameObject": ptr(310)}),
            320: ("GameObject", game_object("Wrong MeshFilter Owner", 321, 3, 322)),
            321: ("Transform", transform(320, (9, 0, 0))),
            322: ("MeshRenderer", objects[4][1] | {"m_GameObject": ptr(320)}),
        })
    (path / "beacons.bundle").write_bytes(bundle({
        CAB: (serialize(objects, externals=(MATERIAL_CAB,)), 4),
        MATERIAL_CAB: (serialize(images), 4),
        RES: (payload + pixels, 0),
    }))
    return path


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    print(make_fixture(parser.parse_args().folder))
