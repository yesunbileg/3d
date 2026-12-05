"""UnityPy adapter. Link source references by serialized file and PathID."""
import math
from collections import Counter, defaultdict
from pathlib import PurePosixPath
from struct import error as StructError
from zlib import crc32

import UnityPy
from PIL import Image
from UnityPy.enums import TextureFormat
from UnityPy.enums.MeshTopology import MeshTopology
from UnityPy.exceptions import TypeTreeError
from UnityPy.files import BundleFile, SerializedFile
from UnityPy.helpers.MeshHelper import MeshHandler
from UnityPy.helpers.PackedBitVector import unpack_floats
from UnityPy.streams import EndianBinaryReader

from .animation import TRANSFORM_BINDINGS, channel_sample, packed_channels, shape_channels
from .common import Hold, category, data_hash, dump, error_text, file_hash
from .effects import EFFECT_RENDERERS, capture_effect
from .materials import TYPED_PREVIEW_PROPERTIES, UnsupportedAOShadow, material_approximations, plan_material
from .textures import write_rgba_half, write_rgba_precision


RENDERERS = {"MeshRenderer", "SkinnedMeshRenderer"}
UNSUPPORTED_RENDERERS = {
    "SpriteRenderer",
    "BillboardRenderer", "TilemapRenderer", "SpriteShapeRenderer", "Terrain",
    "CanvasRenderer", "VisualEffect",
}
SELECTABLE_COMPONENTS = RENDERERS | EFFECT_RENDERERS | UNSUPPORTED_RENDERERS | {"Light"}
FILE_TYPES = {"Texture2D": "Textures", "Sprite": "UI", "Font": "Fonts", "AudioClip": "Audio"}
UNSUPPORTED_TYPES = {"Texture2DArray": "Textures", "Cubemap": "Textures", "TerrainData": "Environments"}

# Best-effort name/dependency discovery skips known input-decoding failures,
# not arbitrary programming errors; conversion diagnoses the selected roots.
DISCOVERY_READ_ERRORS = (ValueError, EOFError, StructError, TypeTreeError)
STREAMED_SCENE_MARKER = "m_IsStreamedSceneAssetBundle"
STREAMED_SCENE_CODE = "unsupported_unity_streamed_scene"
SHADOWS_ONLY = 3  # UnityEngine.Rendering.ShadowCastingMode.ShadowsOnly

# Unity's packed order IDs are XYZ, XZY, YZX, YXZ, ZXY, ZYX. Blender uses the swapped Y/Z basis.
PACKED_EULER_MODES = {0: "XZY", 1: "XYZ", 2: "ZYX", 3: "ZXY", 4: "YXZ", 5: "YZX"}

class UnboundPackedTake(Hold):
    """Supported Transform tracks whose paths are all absent from this owner."""

    def __init__(self, name, bindings):
        self.name = name
        self.bindings = bindings
        missing = ", ".join(sorted({binding["path_hash"] for binding in bindings}))
        super().__init__(f"Clip {name!r} path(s) {missing} matches 0 Transforms under its source Animator")


def values(value, names="xyz"):
    if isinstance(value, dict):
        result = [value[key] for key in names]
    else:
        result = [getattr(value, key) for key in names]
    if not all(math.isfinite(item) for item in result):
        raise Hold("Source contains non-finite values")
    return result


def one_bone_vertex_weights(mesh, decoder, vertex_count):
    """Resolve an indices-only Unity OneBone channel, not missing multi-bone weights."""
    if decoder.m_BoneWeights is not None:
        return decoder.m_BoneWeights
    vd = mesh.m_VertexData
    channels = vd.m_Channels if vd else None
    compressed = mesh.m_CompressedMesh
    variable = mesh.m_VariableBoneCountWeights
    indices = decoder.m_BoneIndices
    if (decoder.version < (2018, 2) or not channels or len(channels) <= 13
            or vd.m_VertexCount != vertex_count or not vd.m_DataSize
            or channels[12].dimension != 0 or channels[13].dimension != 1
            or channels[13].format != 10  # UInt32; only the verified layout
            or mesh.m_Skin or (variable and variable.m_Data)
            or (compressed and (compressed.m_Weights.m_NumItems or compressed.m_BoneIndices.m_NumItems))
            or not indices or len(indices) != vertex_count
            or any(len(row) != 1 or not isinstance(row[0], int) for row in indices)):
        return None
    # A single authored bone index has normalized influence 1. Unity's
    # SkinWeights.OneBone format omits the redundant weight component.
    return [(1.,)] * vertex_count


def property_map(pairs):
    return {str(getattr(key, "name", key)): value for key, value in (pairs or [])}


def legacy_clip_pointers(animation):
    return (pointer for pointer in (animation.m_Animation, *(animation.m_Animations or [])) if pointer)


def controller_assets(graph, pointer):
    controller = graph.resolve(pointer)
    if controller.type.name == "AnimatorOverrideController":
        return controller, graph.resolve(graph.get(controller).m_Controller, "AnimatorController")
    if controller.type.name != "AnimatorController":
        raise Hold(f"Animator controller has unsupported source class {controller.type.name}")
    return None, controller


def riff_chunks(data, start, limit):
    """Yield bounded chunk payload spans; RIFF chunk lengths omit word padding."""
    while start < limit:
        if limit - start < 8:
            raise Hold("WAV contains an incomplete RIFF chunk header")
        size = int.from_bytes(data[start + 4:start + 8], "little")
        end = start + 8 + size
        next_chunk = end + (size & 1)
        if next_chunk > limit:
            raise Hold("WAV RIFF chunk extends beyond its containing resource")
        yield data[start:start + 4], start + 8, end
        start = next_chunk


def validate_wave(data):
    # Identify an intact original RIFF/WAVE resource; no codec conversion.
    if int.from_bytes(data[4:8], "little") + 8 != len(data):
        raise Hold("WAV RIFF length differs from the original resource size")
    audio_format = waveform = False
    for kind, start, end in riff_chunks(data, 12, len(data)):
        if kind == b"fmt ":
            if audio_format or end - start < 16:
                raise Hold("WAV has an incomplete or duplicate format chunk")
            audio_format = True
        elif kind == b"data" or (kind == b"LIST" and data[start:min(start + 4, end)] == b"wavl"):
            if not audio_format:
                raise Hold("WAV waveform data has no preceding format chunk")
            if kind == b"data":
                waveform |= end > start
            else:
                for sub_kind, sub_start, sub_end in riff_chunks(data, start + 4, end):
                    waveform |= sub_kind == b"data" and sub_end > sub_start
    if not waveform:
        raise Hold("WAV has no populated waveform data chunk")


def audio_suffix(data):
    if data.startswith(b"RIFF") and data[8:12] == b"WAVE":
        validate_wave(data)
        return ".wav"
    if data.startswith(b"OggS"):
        return ".ogg"
    if data.startswith((b"FSB4", b"FSB5")):
        return ".fsb"
    if data.startswith(b"ID3"):
        return ".mp3"
    if len(data) > 12 and data[4:8] == b"ftyp":
        return ".m4a"
    raise Hold("Unrecognized original audio payload")


def streamed_scene_evidence(bundle):
    """Identify a scene bundle by its serialized AssetBundle flags, not its name."""
    if not isinstance(bundle, BundleFile):
        return []
    flags = []
    pending = [((), bundle)]
    while pending:
        chain, node = pending.pop()
        if isinstance(node, SerializedFile):
            marker = getattr(node.assetbundle, STREAMED_SCENE_MARKER, None)
            if marker is True or marker is False:
                flags.append({
                    "container_chain": list(chain),
                    "field": STREAMED_SCENE_MARKER,
                    "value": marker,
                })
        else:
            pending.extend(((*chain, name), child) for name, child in getattr(node, "files", {}).items())
    # If one physical bundle advertises both kinds, preserve the current strict
    # extraction path instead of discarding known ordinary asset metadata.
    return flags if flags and all(flag["value"] for flag in flags) else []


class UnityGraph:
    def __init__(self, root, names):
        self.env = UnityPy.Environment(path=str(root))
        self.root = root
        self.sources = {}
        self.resources = defaultdict(list)
        self.serialized = defaultdict(list)
        self.readers = []
        self.errors = []
        self.input_diagnostics = []
        self.objects = {}
        self.containers = defaultdict(set)

        def index(file, physical, chain=()):
            if isinstance(file, SerializedFile):
                self.sources[file] = (physical, *chain)
                self.serialized[file.name.casefold()].append(file)
                self.readers.extend(file.objects.values())
            elif isinstance(file, EndianBinaryReader):
                key = (chain[-1] if chain else physical).replace("\\", "/").rsplit("/", 1)[-1]
                self.resources[key.casefold()].append((physical, chain, file))
            else:
                for name, child in getattr(file, "files", {}).items():
                    index(child, physical, (*chain, name))

        for name in names:
            try:
                loaded = self.env.load_file(str(root / name))
                scene = streamed_scene_evidence(loaded)
                if scene:
                    self.input_diagnostics.append({
                        "source": name,
                        "code": STREAMED_SCENE_CODE,
                        "reason": "Streamed Unity scene bundle is unsupported; select ordinary asset bundles.",
                        "evidence": scene,
                    })
                    continue
                index(loaded, name)
                if loaded is None or (isinstance(loaded, EndianBinaryReader) and
                                      not name.casefold().endswith((".ress", ".resource"))):
                    raise Hold("Expected a readable Unity serialized file or bundle")
            except Exception as exc:
                self.errors.append({"source": name, "reason": error_text(exc)})

        for serial in self.sources:
            bundle = serial.assetbundle
            if bundle:
                for path, info in bundle.m_Container:
                    try:
                        self.containers[self.identity(self.resolve(info.asset))].add(path)
                    except Exception as exc:
                        self.errors.append({"source": self.sources[serial][0], "reason": error_text(exc)})

    def identity(self, reader):
        return data_hash([self.sources[reader.assets_file], reader.path_id, reader.type.name])[:24]

    def reference(self, reader):
        return {
            "id": self.identity(reader), "file": self.sources[reader.assets_file][0],
            "container_chain": list(self.sources[reader.assets_file][1:]),
            "path_id": str(reader.path_id), "class": reader.type.name,
            "version": str(reader.assets_file.unity_version),
        }

    def get(self, reader):
        key = id(reader)
        if key not in self.objects:
            self.objects[key] = reader.parse_as_object()
        return self.objects[key]

    def resolve(self, pointer, expected=None):
        if not pointer:
            raise Hold(f"Missing Unity reference{f' to {expected}' if expected else ''}")
        file_id, path_id = pointer.m_FileID, pointer.m_PathID
        serial = pointer.assetsfile
        if file_id:
            if file_id <= 0 or file_id > len(serial.externals):
                raise Hold(f"Invalid external file index {file_id} for PathID {path_id}")
            basename = serial.externals[file_id - 1].path.replace("\\", "/").rsplit("/", 1)[-1]
            options = self.serialized[basename.casefold()]
            if serial.parent is self.env:
                parent = PurePosixPath(self.sources[serial][0]).parent
                siblings = [item for item in options if item.parent is self.env
                            and PurePosixPath(self.sources[item][0]).parent == parent]
            else:
                siblings = [item for item in options if item.parent is serial.parent]
            if siblings:
                options = siblings
            if len(options) != 1:
                raise Hold(f"Missing or ambiguous external Unity file {basename} for PathID {path_id}")
            serial = options[0]
        reader = serial.objects.get(path_id)
        if reader is None or (expected and reader.type.name != expected):
            raise Hold(f"Unity PathID {path_id} does not resolve to {expected or 'an object'}")
        return reader

    def stream(self, reader, name, offset, size):
        name = name.replace("\\", "/").rsplit("/", 1)[-1]
        options = self.resources[name.casefold()]
        source, *chain = self.sources[reader.assets_file]
        if chain:
            local = [entry for entry in options if entry[0] == source and entry[1][:-1] == tuple(chain[:-1])]
        else:
            local = [entry for entry in options if PurePosixPath(entry[0]).parent == PurePosixPath(source).parent]
        options = local or options
        if len(options) != 1:
            raise Hold(f"Missing or ambiguous streamed payload {name}")
        physical, internal, resource = options[0]
        if offset < 0 or size < 1 or offset + size > resource.Length:
            raise Hold(f"Invalid streamed payload range in {name}")
        resource.Position = offset
        return resource.read_bytes(size), [physical, *internal]

    def object_record(self, reader, name=None, scope=None):
        ref = self.reference(reader)
        container = sorted(self.containers.get(ref["id"], []))
        label = name or getattr(self.get(reader), "m_Name", None) or reader.type.name
        return {
            "id": ref["id"], "name": label, "source": ref, "container": container,
            "category": scope or category(" ".join([label, *container])),
        }


def packed_mesh_uvs(mesh, path_id):
    """Decode Unity's flattened channel-major UV storage without losing channel offsets."""
    compressed = mesh.m_CompressedMesh
    packed = compressed.m_UV if compressed else None
    if not packed or not packed.m_NumItems:
        return {}
    packed_vertices = compressed.m_Vertices.m_NumItems
    count = packed_vertices // 3 if packed_vertices else mesh.m_VertexData.m_VertexCount
    label = f"Unity Mesh PathID {path_id} packed UV"
    if count <= 0 or packed_vertices % 3:
        raise Hold(f"{label}: invalid vertex count")
    info = compressed.m_UVInfo or 0
    dims = {}
    if info:
        for index in range(8):
            bits = (info >> (4 * index)) & 0xf
            if bits & 8:
                raise Hold(f"{label}{index}: unsupported packed UV flag 0x{bits:x}")
            if bits & 4:
                dims[f"UV{index}"] = (bits & 3) + 1
    elif packed.m_NumItems in {count * 2, count * 4}:
        dims = {f"UV{index}": 2 for index in range(packed.m_NumItems // (count * 2))}
    claimed_count = sum(dims.values()) * count
    channels = ", ".join(dims) or "unknown channels"
    if not dims or packed.m_NumItems != claimed_count:
        raise Hold(f"{label} ({channels}): {packed.m_NumItems} items do not match the declared channels")
    bits = packed.m_BitSize
    if (bits is None or not 0 <= bits <= 32 or claimed_count * bits > len(packed.m_Data) * 8
            or not all(v is not None and math.isfinite(v) for v in (packed.m_Start, packed.m_Range))):
        raise Hold(f"{label} ({channels}): invalid encoded UV values or truncated payload")
    uvs, cursor = {}, 0
    for channel, dimension in dims.items():
        length = count * dimension
        uvs[channel] = unpack_floats(packed, cursor, length, shape=(dimension,))
        # UnityPy 1.25.4 replaces this cursor with length (rather than adding it).
        cursor += length
    return uvs


def verified_mesh_uvs(mesh, decoder, packed, count, path_id):
    unpacked = {f"UV{i}": getattr(decoder, f"m_UV{i}") for i in range(8)}
    unpacked = {name: coords for name, coords in unpacked.items() if coords is not None} | packed
    if decoder.version[0] >= 2018:
        # UnityPy's channel indices 4–11 correspond to TEXCOORD0–7.
        channels = mesh.m_VertexData.m_Channels or ()
        for index, channel in enumerate(channels[4:12]):
            name = f"UV{index}"
            dimension = channel.dimension & 0xf
            if dimension and name not in packed:
                coords = unpacked.get(name)
                if not coords or any(len(row) != dimension for row in coords):
                    raise Hold(f"Unity Mesh PathID {path_id} {name}: declared {dimension} components "
                               "but source UV data could not be decoded")
    for name, coords in unpacked.items():
        label = f"Unity Mesh PathID {path_id} {name}"
        if len(coords) != count:
            raise Hold(f"{label}: UV count differs from the vertex count")
        dimension = len(coords[0])
        if dimension not in {2, 3, 4}:
            raise Hold(f"{label}: {dimension} components cannot be represented as a Blender UV layer")
        if any(len(row) != dimension for row in coords):
            raise Hold(f"{label}: inconsistent UV component counts")
        if any(not math.isfinite(v) for row in coords for v in row):
            raise Hold(f"{label}: non-finite UV value")
    return unpacked


class Package:
    def __init__(self, graph, cache, entry):
        self.graph = graph
        self.cache = cache
        self.entry = entry
        self.edges = []
        self.refs = {}
        self.nodes = {}
        self.meshes = {}
        self.materials = {}
        self.images = {}
        self.actions = []
        self.held_actions = []
        self.omitted_source_actions = []
        self.effects = []
        self.lights = []
        self.lod_components = []
        self.lod_renderers = set()
        self.lod_effect_owners = {}
        self.shadow_candidates = []
        self.has_scripted_components = False
        self.animators = []
        self.legacy = []
        self.issues = []
        self.used_clips = set()

    def link(self, origin, relation, target):
        refs = [self.graph.reference(reader) for reader in (origin, target)]
        for ref in refs:
            self.refs[ref["id"]] = ref
        self.edges.append({"from": refs[0]["id"], "link": relation, "to": refs[1]["id"]})
        return refs[1]["id"]

    def target(self, origin, relation, pointer, expected=None):
        reader = self.graph.resolve(pointer, expected)
        return reader, self.link(origin, relation, reader)

    def mesh(self, reader):
        uid = self.graph.identity(reader)
        if uid in self.meshes:
            return self.meshes[uid]
        item = self.graph.get(reader)
        stream = item.m_StreamData
        if stream and stream.path:
            payload, origin = self.graph.stream(reader, stream.path, stream.offset, stream.size)
            # Use the exact resource picked by the graph, including duplicate basenames.
            item.m_VertexData.m_DataSize = payload
            item.m_StreamData = None
            self.cache.mesh_streams[uid] = origin
        if uid in self.cache.mesh_streams:
            self.refs[uid]["stream"] = self.cache.mesh_streams[uid]
        decoder = MeshHandler(item, endianess=reader.assets_file.header.endian)
        packed_uvs = packed_mesh_uvs(item, reader.path_id)
        decoder.process()
        if not decoder.m_Vertices or not item.m_SubMeshes:
            raise Hold("Unity mesh has no vertices or renderable submeshes")
        # Validate the exact serialized index ranges before UnityPy rounds byte
        # offsets down or reads a full face beyond a submesh's last index.
        index_width = 2 if decoder.m_Use16BitIndices else 4
        buffer_count = len(decoder.m_IndexBuffer) if decoder.m_IndexBuffer is not None else 0
        for index, submesh in enumerate(item.m_SubMeshes):
            offset, count = submesh.firstByte, submesh.indexCount
            label = f"Unity Mesh PathID {reader.path_id} submesh {index}"
            if offset < 0 or offset % index_width:
                raise Hold(f"{label} firstByte {offset} is not a valid {index_width}-byte index offset")
            if count < 0 or offset // index_width + count > buffer_count:
                raise Hold(f"{label} firstByte {offset} and indexCount {count} exceed the "
                           f"{buffer_count}-index buffer")
            if submesh.topology == MeshTopology.Triangles:
                if count % 3:
                    raise Hold(f"{label} triangle indexCount {count} is not a multiple of 3")
            elif decoder.version[0] >= 4 and submesh.topology == MeshTopology.Quads and count % 4:
                raise Hold(f"{label} quad indexCount {count} is not a multiple of 4")
        # UnityPy rewrites indexCount when decoding triangle strips. Later renderers
        # can refer to this same parsed Mesh, so keep its serialized ranges intact.
        index_counts = [submesh.indexCount for submesh in item.m_SubMeshes]
        try:
            triangles = decoder.get_triangles()
        finally:
            for submesh, count in zip(item.m_SubMeshes, index_counts, strict=True):
                submesh.indexCount = count
        size = len(decoder.m_Vertices)
        faces, slots = [], []
        for index, (submesh, group) in enumerate(zip(item.m_SubMeshes, triangles, strict=True)):
            base = getattr(submesh, "baseVertex", None) or 0
            for face in group:
                face = [vertex + base for vertex in face]
                if len(face) != 3 or len(set(face)) != 3 or min(face) < 0 or max(face) >= size:
                    raise Hold(f"Invalid triangle indices {face} in Unity Mesh PathID {reader.path_id} submesh {index}")
                faces.append(face)
                slots.append(index)
        if not faces:
            raise Hold("Unity mesh has no faces")
        if any(len(layer) != size for layer in (
            decoder.m_Normals, decoder.m_Colors, decoder.m_Tangents,
        ) if layer is not None):
            raise Hold("Mesh attribute length differs from the vertex count")
        uvs = verified_mesh_uvs(item, decoder, packed_uvs, size, reader.path_id)
        self.meshes[uid] = {
            "id": uid, "name": item.m_Name, "vertices": decoder.m_Vertices, "faces": faces,
            "slots": slots, "submeshes": len(triangles), "normals": decoder.m_Normals,
            "colors": decoder.m_Colors, "tangents": decoder.m_Tangents,
            "blend_shapes": shape_channels(item.m_Shapes, size),
            "uvs": uvs,
        }
        # Keep skin data available to each renderer sharing the source mesh.
        bind = []
        for matrix in item.m_BindPose or []:
            bind.append([values(matrix, [f"e{row}{col}" for col in range(4)]) for row in range(4)])
        variable = item.m_VariableBoneCountWeights
        self.meshes[uid]["skin_data"] = {
            "bind": bind, "indices": decoder.m_BoneIndices,
            "weights": one_bone_vertex_weights(item, decoder, size),
            "variable_influences": bool(variable and variable.m_Data),
            "bone_hashes": [int(h) & 0xffffffff for h in (item.m_BoneNameHashes or [])],
            "root_hash": int(getattr(item, "m_RootBoneNameHash", 0) or 0) & 0xffffffff,
        }
        return self.meshes[uid]

    def material(self, reader):
        uid = self.graph.identity(reader)
        if uid in self.materials:
            return
        material = self.graph.get(reader)
        shader_reader, shader_id = self.target(reader, "shader", material.m_Shader, "Shader")
        shader = self.graph.get(shader_reader)
        name = getattr(shader.m_ParsedForm, "m_Name", None) or shader.m_Name
        shader_properties = None
        if name in TYPED_PREVIEW_PROPERTIES:
            props = getattr(getattr(shader.m_ParsedForm, "m_PropInfo", None), "m_Props", None) or []
            shader_properties = {prop.m_Name: prop.m_Type for prop in props}
        properties = material.m_SavedProperties
        floats = property_map(properties.m_Floats)
        ints = property_map(properties.m_Ints)
        colors = {key: values(value, "rgba") for key, value in property_map(properties.m_Colors).items()}
        texenvs = property_map(properties.m_TexEnvs)
        keywords = material.m_ValidKeywords
        if keywords is None:
            keywords = material.m_ShaderKeywords or []
        textures = {
            slot: {
                "reference": [item.m_Texture.m_FileID, str(item.m_Texture.m_PathID)] if item.m_Texture else None,
                "scale": values(item.m_Scale, "xy"), "offset": values(item.m_Offset, "xy"),
            } for slot, item in texenvs.items()
        }

        def resolve_texture(slot, usage="color"):
            # Compiled normal payloads can use platform-specific swizzles.
            if usage == "normal":
                return None
            texture, image_id = self.target(reader, slot, texenvs[slot].m_Texture, "Texture2D")
            image = self.cache.texture(texture)
            if image.get("stream"):
                self.refs[image_id]["stream"] = image["stream"]
            if image["wrap"] not in {0, 1}:
                raise Hold(f"Texture {image['name']!r} uses unsupported wrap settings")
            if usage == "packed":
                image_id += "-packed"
                image = image | {"id": image_id, "alpha_mode": "CHANNEL_PACKED"}
            self.images[image_id] = image
            return {"image": image_id, "scale": textures[slot]["scale"], "offset": textures[slot]["offset"]}

        self.materials[uid] = plan_material(
            uid, material.m_Name, name, shader_id, textures=textures, floats=floats, ints=ints, colors=colors,
            keywords=keywords.split() if isinstance(keywords, str) else keywords,
            render_queue=material.m_CustomRenderQueue, preview=self.cache.material_preview,
            resolve_texture=resolve_texture, shader_properties=shader_properties,
        )

    def visit(self, reader, parent=None, active=True, runtime_controlled=False):
        item = self.graph.get(reader)
        uid = self.graph.identity(reader)
        if uid in self.nodes:
            raise Hold("Unity Transform hierarchy has a repeated node or cycle")
        game_object, gid = self.target(reader, "game_object", item.m_GameObject, "GameObject")
        obj = self.graph.get(game_object)
        components = self.cache.components(game_object)
        kinds = {comp.type.name for comp in components}
        self.has_scripted_components |= "MonoBehaviour" in kinds
        runtime_controlled |= bool(kinds & {"MonoBehaviour", "Animation", "Animator"})
        matched = [ref for ref in components if ref.type.name in {"Transform", "RectTransform"}]
        if matched != [reader]:
            raise Hold(f"GameObject {obj.m_Name!r} has an invalid Transform binding")
        node = {
            "id": uid, "game_object": gid, "name": obj.m_Name,
            "parent": parent, "position": values(item.m_LocalPosition),
            "rotation": values(item.m_LocalRotation, "xyzw"), "scale": values(item.m_LocalScale),
            "active_self": bool(obj.m_IsActive), "active": bool(active and obj.m_IsActive), "renderers": [],
        }
        self.nodes[uid] = node
        for comp in components:
            kind = comp.type.name
            if kind in RENDERERS:
                renderer_id = self.link(game_object, "renderer", comp)
                try:
                    shadow_candidate = (
                        self.cache.material_preview and node["active"] and parent is not None
                        and obj.m_Name == "ShadowPlane" and not item.m_Children and not runtime_controlled
                        and len(components) == 3 and kinds == {"Transform", "MeshFilter", "MeshRenderer"}
                    )
                    self.renderer(comp, node, game_object, components, renderer_id, shadow_candidate=shadow_candidate)
                except Exception as exc:
                    self.issues.append(f"{obj.m_Name} {kind}: {error_text(exc)}")
            elif kind in {"Animation", "Animator"}:
                try:
                    self.require_owner(comp, game_object)
                    self.link(game_object, "animation_component", comp)
                    (self.animators if kind == "Animator" else self.legacy).append((comp, uid))
                except Exception as exc:
                    self.issues.append(f"{obj.m_Name} {kind}: {error_text(exc)}")
            elif kind in EFFECT_RENDERERS:
                self.lod_effect_owners[self.graph.identity(comp)] = game_object
                effect = capture_effect(self, game_object, comp, node, components, runtime_controlled)
                self.effects.append(effect)
                self.issues.extend(f"{obj.m_Name} {kind} PathID {comp.path_id}: {reason}"
                                   for reason in effect["reasons"])
            elif kind == "Light":
                label = f"{obj.m_Name} Light PathID {comp.path_id}"
                try:
                    light = self.require_owner(comp, game_object)
                    if not all(map(math.isfinite, (light.m_Intensity, light.m_Range))):
                        raise Hold("Source Light intensity or range is not finite")
                    self.link(game_object, "light_component", comp)
                    self.lights.append({
                        "source": self.graph.reference(comp), "owner": self.graph.reference(game_object),
                        "transform": uid, "type": int(light.m_Type), "color": values(light.m_Color, "rgba"),
                        "intensity": light.m_Intensity, "range": light.m_Range,
                        "enabled_component": bool(light.m_Enabled), "active_in_hierarchy": node["active"],
                    })
                    self.issues.append(f"{label}: Unity lighting and runtime on/off are not verified")
                except Exception as exc:
                    self.issues.append(f"{label}: {error_text(exc)}")
            elif kind == "LODGroup":
                self.lod_components.append((comp, game_object, uid))
            elif kind in UNSUPPORTED_RENDERERS:
                self.issues.append(f"{obj.m_Name} uses {kind}")
        for child in item.m_Children or []:
            child_reader, child_id = self.target(reader, "child", child)
            actual_parent = self.graph.resolve(self.graph.get(child_reader).m_Father)
            if child_reader.type.name not in {"Transform", "RectTransform"} or actual_parent != reader:
                raise Hold("Unity child link disagrees with the source parent")
            self.visit(child_reader, uid, node["active"], runtime_controlled)

    def require_owner(self, reader, expected):
        obj = self.graph.get(reader)
        actual = self.graph.resolve(obj.m_GameObject, "GameObject")
        if actual != expected:
            found = self.graph.reference(actual)
            wanted = self.graph.reference(expected)
            raise Hold(f"{reader.type.name} PathID {reader.path_id} declares GameObject PathID {found['path_id']} "
                       f"in {found['file']}, but the component list belongs to GameObject PathID {wanted['path_id']} "
                       f"in {wanted['file']}")
        return obj

    def renderer(self, reader, node, game_object, components, renderer_id, *, shadow_candidate=False):
        obj = self.require_owner(reader, game_object)
        self.lod_renderers.add(renderer_id)
        if getattr(obj, "m_CastShadows", None) == SHADOWS_ONLY:
            ref = self.graph.reference(reader)
            raise Hold(f"{ref['file']} {reader.type.name} PathID {ref['path_id']} uses m_CastShadows=3 "
                       "(ShadowsOnly): no verified Blender mapping that hides the surface from the camera "
                       "while retaining cast shadows")
        batch = getattr(obj, "m_StaticBatchInfo", None)
        if ((batch and batch.subMeshCount) or getattr(obj, "m_SubsetIndices", None)
                or getattr(obj, "m_AdditionalVertexStreams", None) or getattr(obj, "m_EnlightenVertexStream", None)):
            raise Hold("Renderer uses static batching or additional vertex streams")
        if reader.type.name == "MeshRenderer":
            filters = [item for item in components if item.type.name == "MeshFilter"]
            if len(filters) != 1:
                raise Hold("MeshRenderer has no unique MeshFilter")
            owner = filters[0]
            mesh_owner = self.require_owner(owner, game_object)
            self.link(reader, "mesh_filter", owner)
        else:
            owner, mesh_owner = reader, obj
        source_mesh, mesh_id = self.target(owner, "mesh", mesh_owner.m_Mesh, "Mesh")
        self.cache.used_meshes.add(mesh_id)
        mesh = self.mesh(source_mesh)
        materials, shadow_errors = [], []
        if len(obj.m_Materials) != mesh["submeshes"]:
            raise Hold("Material slot count differs from Unity submesh count")
        for index, pointer in enumerate(obj.m_Materials):
            material, mid = self.target(reader, f"material[{index}]", pointer, "Material")
            try:
                self.material(material)
            except UnsupportedAOShadow as exc:
                if (not shadow_candidate or not obj.m_Enabled or mesh["blend_shapes"]
                        or any(mesh["skin_data"].values())):
                    raise
                shadow_errors.append(exc)
                continue
            converted = self.materials[mid]
            emission = converted["emission"]
            has_texture = (converted["base"] or converted["normal"] or converted["metallic_map"]
                           or (emission and emission["texture"]))
            if has_texture and "UV0" not in mesh["uvs"]:
                raise Hold("A textured material has no source UV0 layer")
            materials.append(mid)
        if shadow_errors:
            if materials:
                raise shadow_errors[0]
            self.shadow_candidates.append((node["id"], renderer_id, str(shadow_errors[0])))
            return
        skin = None
        morph_only = False
        shape_weights = [0.] * len(mesh["blend_shapes"])
        if reader.type.name == "SkinnedMeshRenderer":
            weights = getattr(obj, "m_BlendShapeWeights", None)
            if weights:
                if len(weights) != len(shape_weights) or not all(map(math.isfinite, weights)):
                    raise Hold("Renderer blend shape weight count or values differ from its source mesh")
                shape_weights = weights
            bone_ids = [
                self.target(reader, f"bone[{index}]", bone, "Transform")[1]
                for index, bone in enumerate(obj.m_Bones)
            ]
            root_bone = getattr(obj, "m_RootBone", None)
            if root_bone:
                self.target(reader, "root_bone", root_bone, "Transform")
            data = mesh["skin_data"]
            ref = self.graph.reference(reader)
            label = f"Skin in {ref['file']} PathID {ref['path_id']} (Mesh PathID {source_mesh.path_id})"
            if data["variable_influences"]:
                raise Hold(f"{label} uses a variable bone influence stream")
            if not bone_ids:
                morph_only = bool(mesh["blend_shapes"]) and not (
                    root_bone or data["bind"] or data["bone_hashes"] or data["root_hash"]
                    or data["weights"] or data["indices"])
                if not morph_only:
                    raise Hold(f"{label} has no explicit bone pointers and cannot prove a bone-free morph-only mesh")
            if not morph_only:
                if len(set(bone_ids)) != len(bone_ids):
                    raise Hold(f"{label} has {len(set(bone_ids))} distinct bone pointers of {len(bone_ids)}")
                if len(data["bind"]) != len(bone_ids):
                    raise Hold(f"{label} expected {len(bone_ids)} bind poses from source bone pointers, "
                               f"found {len(data['bind'])}")
                count = len(mesh["vertices"])
                weight_rows = len(data["weights"] or [])
                index_rows = len(data["indices"] or [])
                if weight_rows != count or index_rows != count:
                    raise Hold(f"{label} expected {count} vertex weight and index rows, found {weight_rows} and {index_rows}")
                weights = []
                for indices, influence in zip(data["indices"], data["weights"], strict=True):
                    value = [[int(index), weight] for index, weight in zip(indices, influence, strict=True) if weight > 0]
                    if (any(not math.isfinite(w) or w < 0 for w in influence)
                            or any(not 0 <= idx < len(bone_ids) for idx, weight in value)
                            or len({idx for idx, weight in value}) != len(value)
                            or not math.isclose(sum(w for _, w in value), 1, abs_tol=0.002)):
                        raise Hold("Skinned mesh has invalid or unsupported source weights")
                    weights.append(value)
                skin = {"bones": bone_ids, "bind": data["bind"], "weights": weights}
        node["renderers"].append({
            "id": renderer_id, "mesh": mesh_id, "materials": materials,
            "component_enabled": bool(obj.m_Enabled),
            "morph_only": morph_only,
            "enabled": bool(obj.m_Enabled and node["active"]), "skin": skin, "blend_weights": shape_weights,
        })

    def lod_group(self, reader, owner, node_id):
        group = self.require_owner(reader, owner)
        ref = self.graph.reference(reader)
        self.link(owner, "lod_group", reader)
        if not math.isfinite(group.m_Size) or group.m_Size < 0:
            raise Hold(f"Invalid LODGroup size {group.m_Size:g}")
        levels = []
        effect_ids = set()
        previous = 1.
        for index, level in enumerate(group.m_LODs):
            height = level.screenRelativeHeight
            if not 0 <= height <= previous:
                raise Hold(f"LOD {index} screen-relative threshold {height:g} is outside [0, {previous:g}]")
            previous = height
            width = level.fadeTransitionWidth
            if width is not None and not 0 <= width <= 1:
                raise Hold(f"LOD {index} fade transition width {width:g} is outside [0, 1]")
            ids, pointers = [], []
            for slot, item in enumerate(level.renderers):
                pointer = item.renderer
                pointers.append([pointer.m_FileID, str(pointer.m_PathID)])
                if not pointer:
                    ids.append(None)
                    continue
                try:
                    target = self.graph.resolve(pointer)
                except Hold as exc:
                    raise Hold(f"LOD {index} renderer slot {slot} FileID {pointer.m_FileID} "
                               f"PathID {pointer.m_PathID}: {exc}") from exc
                # A source LOD pointer can cross Transform branches within the exported root.
                uid = self.graph.identity(target)
                effect_owner = self.lod_effect_owners.get(uid)
                if effect_owner is not None:
                    self.require_owner(target, effect_owner)
                    effect_ids.add(uid)
                elif uid not in self.lod_renderers:
                    target_ref = self.graph.reference(target)
                    raise Hold(f"LOD {index} renderer slot {slot} points to {target_ref['file']} "
                               f"{target.type.name} PathID {target.path_id} outside the verified renderers of this asset")
                ids.append(self.link(reader, f"lod[{index}].renderer[{slot}]", target))
            levels.append({"screen_relative_height": height, "fade_transition_width": width,
                           "fade_mode": level.fadeMode, "renderer_ids": ids, "renderer_pointers": pointers})
        metadata = {
            "source": ref, "owner": self.graph.reference(owner), "transform": node_id,
            "enabled": bool(group.m_Enabled), "local_reference_point": values(group.m_LocalReferencePoint),
            "size": group.m_Size, "fade_mode": group.m_FadeMode, "animate_cross_fading": group.m_AnimateCrossFading,
            "last_lod_is_billboard": group.m_LastLODIsBillboard, "global_illumination_lod": group.m_GlobalIlluminationLOD,
            "levels": levels,
        }
        if effect_ids:
            metadata["effect_renderer_ids"] = sorted(effect_ids)
        return metadata

    def lod_previews(self, renderers):
        groups, owners = [], {}
        members, visible = set(), set()
        for reader, owner, node in self.lod_components:
            ref = self.graph.reference(reader)
            label = f"{ref['file']} LODGroup PathID {ref['path_id']} on GameObject PathID {owner.path_id}"
            try:
                group = self.lod_group(reader, owner, node)
                groups.append(group)
                if group.get("effect_renderer_ids"):
                    for uid in group["effect_renderer_ids"]:
                        target = self.refs[uid]
                        self.issues.append(
                            f"{label}: {target['class']} PathID {target['path_id']} in {target['file']} "
                            "is linked in source, but LOD-controlled effect playback is unsupported"
                        )
                    # Preserve the source evidence without treating effects as mesh previews.
                    continue
                levels = group["levels"]
                ids = {uid for level in levels for uid in level["renderer_ids"] if uid is not None}
                members.update(ids)
                if group["enabled"] and levels:
                    for uid in sorted(ids):
                        if uid in owners:
                            target = self.refs[uid]
                            raise Hold(f"Renderer PathID {target['path_id']} also belongs to enabled "
                                       f"LODGroup PathID {owners[uid]['path_id']} in {owners[uid]['file']}")
                        owners[uid] = ref
                    visible.update(levels[0]["renderer_ids"])
            except Exception as exc:
                self.issues.append(f"{label}: {error_text(exc)}")
        for renderer in renderers:
            uid = renderer["id"]
            if uid in members:
                renderer["lod_visible"] = uid not in owners or uid in visible
                renderer["enabled"] &= renderer["lod_visible"]
        if groups and renderers and not any(r.get("lod_visible", True) for r in renderers):
            self.issues.append("No LOD level 0 or independent source renderer is available for a static thumbnail")
        return groups

    def original_animations(self):
        for comp, node in self.animators:
            try:
                obj = self.graph.get(comp)
                if obj.m_Avatar:
                    self.target(comp, "avatar", obj.m_Avatar, "Avatar")
                if obj.m_HasTransformHierarchy is False:
                    self.issues.append("Animator uses an optimized Transform hierarchy")
                if obj.m_Controller:
                    self.controller_clips(comp, node, obj)
            except Exception as exc:
                self.issues.append(f"Animator: {error_text(exc)}")
        for comp, node in self.legacy:
            try:
                obj = self.graph.get(comp)
                clips = {}
                for pointer in legacy_clip_pointers(obj):
                    clip = self.graph.resolve(pointer, "AnimationClip")
                    clips[self.graph.identity(clip)] = clip
                for reader in (clips[uid] for uid in sorted(clips)):
                    clip_id = self.link(comp, "legacy_clip", reader)
                    self.used_clips.add(clip_id)
                    self.action(reader, clip_id, node, comp)
            except Exception as exc:
                self.issues.append(f"Animation: {error_text(exc)}")

    def controller_clips(self, component, root_id, animator):
        override_controller, reader = controller_assets(self.graph, animator.m_Controller)
        self.link(component, "controller", override_controller or reader)
        overrides = {}
        if override_controller is not None:
            for override in self.graph.get(override_controller).m_Clips or []:
                _, original_id = self.target(override_controller, "m_OriginalClip", override.m_OriginalClip, "AnimationClip")
                self.used_clips.add(original_id)
                if override.m_OverrideClip:
                    clip, clip_id = self.target(override_controller, "m_OverrideClip", override.m_OverrideClip, "AnimationClip")
                    self.used_clips.add(clip_id)
                    overrides[original_id] = (clip, clip_id)
            self.link(override_controller, "base_controller", reader)
        takes = {}
        for pointer in self.graph.get(reader).m_AnimationClips or []:
            clip, clip_id = self.target(reader, "controller_clip", pointer, "AnimationClip")
            self.used_clips.add(clip_id)
            effective, effective_id = overrides.get(clip_id, (clip, clip_id))
            takes[effective_id] = effective
        omitted = []
        validated = False
        for clip_id, clip in takes.items():
            if animator.m_HasTransformHierarchy is False:
                continue
            try:
                self.action(clip, clip_id, root_id, component)
                validated = True
            except UnboundPackedTake as exc:
                omitted.append({
                    "name": exc.name, "source": self.refs[clip_id], "owner": self.refs[root_id],
                    "owner_component": self.refs[self.graph.identity(component)],
                    "unmatched_bindings": exc.bindings, "playback_validation": "not_run",
                    "reason": str(exc),
                })
            except Exception as exc:
                source = self.graph.reference(clip)
                self.issues.append(f"{source['file']} PathID {source['path_id']}: {error_text(exc)}")
        for take in omitted:
            ref = take["source"]
            if validated:
                self.omitted_source_actions.append(take)
            else:
                self.issues.append(f"{ref['file']} PathID {ref['path_id']}: {take['reason']}; "
                                   "no independently bound take remains for this Animator")

    def packed_action(self, clip, clip_id, root_id, component=None):
        muscle = clip.m_MuscleClip
        if clip.m_Events:
            raise Hold(f"Clip {clip.m_Name!r} has Unity event callbacks")
        if clip.m_HasMotionFloatCurves or muscle.m_Mirror:
            raise Hold(f"Clip {clip.m_Name!r} uses motion float curves or mirroring")
        generic_root = bool(clip.m_HasGenericRootTransform)
        if not math.isfinite(muscle.m_CycleOffset):
            raise Hold(f"Clip {clip.m_Name!r} has a non-finite loop cycle offset")
        unqualified_loop = muscle.m_CycleOffset or (muscle.m_LoopTime and muscle.m_LoopBlend)
        duration, decoded = packed_channels(clip)
        unmapped = []
        if generic_root:
            # Diagnostic only: the exact serialized local Euler track on an
            # Animator's root is not its Unity-evaluated root motion.
            root_reason = f"Clip {clip.m_Name!r} uses unverified generic root motion"
            root_curves = [(target, keys) for target, keys in decoded
                           if (target.typeID or target.classID) == 4 and not target.path and target.attribute == 4]
            if len(root_curves) != 1:
                raise Hold(root_reason)
            if len(decoded) > 1:
                # Ensure the other records are only native scalar channels on
                # the same, unique source MeshRenderer. Preserve their raw IDs
                # but not their values or any guessed material meaning.
                renderers = [item["id"] for item in self.nodes[root_id]["renderers"]
                             if self.refs[item["id"]]["class"] == "MeshRenderer"]
                if len(renderers) != 1:
                    raise Hold(root_reason)
                attributes = set()
                for target, keys in decoded:
                    if target is root_curves[0][0]:
                        continue
                    attribute = target.attribute & 0xffffffff
                    if ((target.typeID or target.classID) != 23 or target.path or target.customType != 22
                            or target.script or target.isPPtrCurve or target.isIntCurve
                            or len(keys) != 1 or attribute in attributes):
                        raise Hold(root_reason)
                    attributes.add(attribute)
                    unmapped.append({"renderer": renderers[0], "class_id": 23,
                                     "custom_type": 22, "attribute": f"0x{attribute:08x}"})
            decoded = root_curves
        children = defaultdict(list)
        for uid, node in self.nodes.items():
            children[node["parent"]].append((uid, node["name"]))
        paths = defaultdict(list)
        paths[0].append((root_id, ""))
        stack = [(root_id, "")]
        while stack:
            parent, prefix = stack.pop()
            for uid, name in children[parent]:
                path = f"{prefix}/{name}" if prefix else name
                paths[crc32(path.encode("utf-8"))].append((uid, path))
                stack.append((uid, path))

        unbound = {}
        # Only an entirely unbound, otherwise supported Transform take can be
        # omitted. A partial, ambiguous, or runtime-dependent take remains HOLD.
        if not unqualified_loop and not generic_root:
            for target, _ in decoded:
                kind = target.typeID or target.classID
                path_hash = target.path & 0xffffffff
                prop, _ = TRANSFORM_BINDINGS.get(target.attribute, (None, 1))
                custom_types = PACKED_EULER_MODES if prop == "rotation_euler" else (0,)
                key = (path_hash, target.attribute)
                if (kind != 4 or target.isPPtrCurve or target.isIntCurve or target.script
                        or prop is None or target.customType not in custom_types
                        or paths[path_hash] or key in unbound):
                    break
                unbound[key] = {"path_hash": f"0x{path_hash:08x}", "attribute": target.attribute,
                                "custom_type": target.customType, "property": prop}
            else:
                if unbound:
                    raise UnboundPackedTake(clip.m_Name, list(unbound.values()))

        curves, edges, targets = [], [], set()
        for target, keys in decoded:
            kind = target.typeID or target.classID
            path_hash = target.path & 0xffffffff
            if kind == 95:
                # Unity ClassID identifies the component, not the runtime property.
                raise Hold(f"Clip {clip.m_Name!r} has unsupported packed binding class 95 (Animator), "
                           f"attribute {target.attribute}, path 0x{path_hash:08x}, custom type "
                           f"{target.customType}; Unity runtime target and playback are not verified")
            if kind not in {1, 4, 137} or target.isPPtrCurve or target.isIntCurve or target.script:
                raise Hold(f"Clip {clip.m_Name!r} has unsupported packed binding class {kind}, "
                           f"attribute {target.attribute}, path 0x{path_hash:08x}")
            matches = paths[path_hash]
            if len(matches) != 1:
                raise Hold(f"Clip {clip.m_Name!r} path 0x{path_hash:08x} matches {len(matches)} Transforms "
                           "under its source Animator")
            node, source_path = matches[0]
            if kind == 1:
                if (target.attribute & 0xffffffff != crc32(b"m_IsActive") or target.customType != 0
                        or node == root_id or len(keys) != 1
                        or any(key[1] not in (0., 1.) or key[2] or key[3] or key[5]
                               or (i < len(keys[0])-1 and key[4] != "CONSTANT"
                                   and key[1] != keys[0][i+1][1])
                               for i, key in enumerate(keys[0]))):
                    raise Hold(f"Clip {clip.m_Name!r} uses unsupported non-binary or root activation")
                # Only static visual descendants; disabling an Animator or a skinned/effect owner
                # requires a separate Unity-runtime adapter.
                pending = [node]
                while pending:
                    uid = pending.pop()
                    if any(owner == uid for _, owner in self.animators + self.legacy):
                        raise Hold("Activation subtree contains its own animation component")
                    if any(r["skin"] or r.get("line") or self.meshes[r["mesh"]].get("blend_shapes")
                           for r in self.nodes[uid]["renderers"]):
                        raise Hold("Activation of skinned, morph, or effect geometry needs separate validation")
                    pending.extend(child for child, _ in children[uid])
                keys = [[[key[0], key[1], 0., 0., "CONSTANT", 0.] for key in keys[0]]]
                prop = "activation"
                binding = {"node": node, "path": prop}
                destination, relation = node, f"m_IsActive:{source_path}"
            elif kind == 4:
                prop, _ = TRANSFORM_BINDINGS.get(target.attribute, (None, 1))
                custom_types = PACKED_EULER_MODES if prop == "rotation_euler" else (0,)
                if prop is None or target.customType not in custom_types:
                    raise Hold(f"Clip {clip.m_Name!r} uses unsupported Transform attribute {target.attribute}, "
                               f"custom type {target.customType}")
                binding = {"node": node, "path": prop}
                if prop == "rotation_euler":
                    binding["rotation_order"] = PACKED_EULER_MODES[target.customType]
                destination, relation = node, f"{prop}:{source_path}"
            else:
                shape_hash = target.attribute & 0xffffffff
                shapes = [(renderer["id"], shape["name"]) for renderer in self.nodes[node]["renderers"]
                          for shape in self.meshes[renderer["mesh"]]["blend_shapes"] if shape["hash"] == shape_hash]
                if len(shapes) != 1 or target.customType not in {0, 20}:
                    raise Hold(f"Clip {clip.m_Name!r} blend shape 0x{shape_hash:08x} matches "
                               f"{len(shapes)} channels on source path {source_path!r}")
                destination, shape_name = shapes[0]
                prop = f"blendShape.{shape_name}"
                binding = {"renderer": destination, "shape": shape_hash, "path": prop}
                relation = f"{prop}:{source_path}"
            if (destination, prop) in targets:
                raise Hold(f"Clip {clip.m_Name!r} binds {prop!r} twice on {source_path!r}")
            targets.add((destination, prop))
            curves.append(binding | {"channels": keys})
            edges.append({"from": clip_id, "link": relation, "to": destination})
        action = {
            "id": clip_id, "name": clip.m_Name, "owner": root_id, "encoding": "packed",
            "wrap": 2 if muscle.m_LoopTime else 1, "duration": duration,
            "sample_rate": clip.m_SampleRate, "curves": curves,
        }
        if unqualified_loop or generic_root:
            # Proven authored curves do not qualify Unity's runtime loop
            # correction or root motion. Do not enqueue these Blender jobs.
            reasons = []
            if unqualified_loop:
                reasons.append("a loop cycle offset or loop pose blending")
            if generic_root:
                reasons.append("a generic root Transform requiring Unity root-motion evaluation")
            if unmapped:
                reasons.append("unmapped MeshRenderer scalar bindings")
            reason = f"Clip {clip.m_Name!r} uses " + " and ".join(reasons)
            loop_settings = {"loop_time": bool(muscle.m_LoopTime),
                             "loop_pose_blend": bool(muscle.m_LoopBlend),
                             "cycle_offset": muscle.m_CycleOffset}
            held = action | {"hold_reason": reason, "source_loop_settings": loop_settings}
            if generic_root:
                held["source_generic_root_transform"] = True
            if unmapped:
                held["unmapped_source_bindings"] = unmapped
            if component is not None:
                held["owner_component"] = self.graph.identity(component)
            self.held_actions.append(held)
            self.edges.extend(edges)
            raise Hold(reason)
        self.edges.extend(edges)
        self.actions.append(action)

    def action(self, reader, clip_id, root_id, component=None):
        clip = self.graph.get(reader)
        if not clip.m_Legacy and clip.m_MuscleClipSize:
            self.packed_action(clip, clip_id, root_id, component)
            return
        unsupported = (
            "m_CompressedRotationCurves", "m_EulerCurves",
            "m_FloatCurves", "m_PPtrCurves", "m_Events", "m_MuscleClipSize",
            "m_HasMotionFloatCurves", "m_HasGenericRootTransform", "m_Compressed",
        )
        # Parse the raw record too. Older UnityPy class variants can omit optional fields.
        raw = reader.parse_as_dict()
        if not (raw.get("m_Legacy") or raw.get("m_AnimationType") == 1) or any(raw.get(key) for key in unsupported):
            raise Hold(f"Clip {clip.m_Name!r} uses unsupported legacy curves or events")
        if clip.m_WrapMode not in {0, 1, 2, 8}:
            raise Hold(f"Clip {clip.m_Name!r} has unsupported wrap mode {clip.m_WrapMode}")
        children = defaultdict(list)
        for uid, spec in self.nodes.items():
            children[spec["parent"]].append((spec["name"], uid))
        bindings = {}
        for prop, curves in (("location", raw["m_PositionCurves"]), ("scale", raw["m_ScaleCurves"]),
                             ("rotation_quaternion", raw.get("m_RotationCurves", []))):
            for curve in curves:
                node = root_id
                if curve["path"]:
                    for name in curve["path"].split("/"):
                        matches = [uid for label, uid in children[node] if label == name]
                        if len(matches) != 1:
                            raise Hold(f"Clip {clip.m_Name!r} has an ambiguous or missing path {curve['path']!r}")
                        node = matches[0]
                key = (node, prop)
                if key in bindings:
                    raise Hold(f"Clip {clip.m_Name!r} binds {prop} twice on one Transform")
                animation = curve["curve"]
                if any(animation[mode] not in {0, 2} for mode in ("m_PreInfinity", "m_PostInfinity")):
                    raise Hold(f"Clip {clip.m_Name!r} uses unsupported curve extrapolation")
                keys = []
                for sample in animation["m_Curve"]:
                    time = sample["time"]
                    if (not math.isfinite(time) or time < 0 or (keys and time <= keys[-1][0])
                            or sample.get("weightedMode", 0)):
                        raise Hold(f"Clip {clip.m_Name!r} has unsupported key timing or weights")
                    names = "xyzw" if prop == "rotation_quaternion" else "xyz"
                    value, incoming, outgoing = (values(sample[field], names) for field in ("value", "inSlope", "outSlope"))
                    if prop == "rotation_quaternion":
                        if (not math.isclose(sum(v*v for v in value), 1., abs_tol=.002)
                                or any(incoming) or any(outgoing)
                                or (keys and sum(a*b for a,b in zip(keys[-1][1], value, strict=True)) < 0)):
                            raise Hold(f"Clip {clip.m_Name!r} quaternion curve needs verified nonzero tangents or sign handling")
                    keys.append([time, value, incoming, outgoing])
                if not keys:
                    raise Hold(f"Clip {clip.m_Name!r} has an empty Transform curve")
                bindings[key] = keys
                self.edges.append({"from": clip_id, "link": f"{prop}:{curve['path']}", "to": node})
        if not bindings:
            raise Hold(f"Clip {clip.m_Name!r} has no supported Transform curves")
        if clip.m_WrapMode == 2:
            ranges = {(keys[0][0], keys[-1][0]) for keys in bindings.values()}
            start, end = next(iter(ranges))
            if len(ranges) != 1 or start != 0 or end <= start:
                raise Hold(f"Looping clip {clip.m_Name!r} has different curve ranges")
        self.actions.append({
            "id": clip_id, "name": clip.m_Name, "owner": root_id,
            "wrap": clip.m_WrapMode, "sample_rate": clip.m_SampleRate,
            "duration": max(keys[-1][0] for keys in bindings.values()),
            "curves": [
                {"node": node, "path": prop, "channels": [
                    [[t, v[i], a[i], b[i], "BEZIER", 0.] for t, v, a, b in keys] for i in range(4)
                ]} if prop == "rotation_quaternion" else {"node": node, "path": prop, "keys": keys}
                for (node, prop), keys in bindings.items()
            ],
        })

    def decorative_shadow_previews(self, renderers, lod_groups):
        if not self.shadow_candidates:
            return []
        reasons = []
        lod_ids = {rid for group in lod_groups for level in group["levels"] for rid in level["renderer_ids"]}
        bone_ids = {edge["to"] for edge in self.edges
                    if edge["link"] == "root_bone" or edge["link"].startswith("bone[")}
        # Unsupported animation or behaviours may point to the candidate without
        # a complete binding graph. Do not read scripts or guess what they control.
        safe = (not self.issues and not self.animators and not self.legacy and not self.has_scripted_components
                and any(item["enabled"] for item in renderers))
        for node_id, renderer_id, reason in self.shadow_candidates:
            node = self.nodes[node_id]
            owner = self.refs[node["game_object"]]
            renderer = self.refs[renderer_id]
            label = (f"{owner['file']} ShadowPlane GameObject PathID {owner['path_id']} "
                     f"MeshRenderer PathID {renderer['path_id']}")
            if not safe or renderer_id in lod_ids or node_id in bone_ids:
                self.issues.append(f"{label}: {reason}")
            else:
                reasons.append(f"{label}: omitted the isolated decorative renderer: {reason}")
        return reasons

    def extract(self, root):
        game_object = self.graph.resolve(self.graph.get(root).m_GameObject, "GameObject")
        self.link(game_object, "transform", root)
        self.visit(root)
        self.original_animations()
        rendered = [render for node in self.nodes.values() for render in node["renderers"]]
        lod_groups = self.lod_previews(rendered)
        for renderer in rendered:
            skin = renderer["skin"]
            if skin and not set(skin["bones"]) <= self.nodes.keys():
                self.issues.append("Skin bones reference Transforms outside this asset")
        if not rendered and not self.issues:
            self.issues.append("No reconstructable source mesh")
        if (any(b["path"] == "activation" for c in self.actions for b in c["curves"])
                and rendered and not any(r["enabled"] for r in rendered)):
            self.issues.append("Activation asset has no initially visible source renderer for the thumbnail")
        preview_reasons = self.decorative_shadow_previews(rendered, lod_groups)
        for take in self.omitted_source_actions:
            ref, owner = take["source"], take["owner_component"]
            preview_reasons.append(f"{ref['file']} PathID {ref['path_id']} not exported "
                                   f"(Animator PathID {owner['path_id']} in {owner['file']}): {take['reason']}")
        for group in lod_groups:
            if group.get("effect_renderer_ids"):
                continue
            ref = group["source"]
            visibility = ("Static level 0 visibility" if group["enabled"] and group["levels"]
                          else "Source renderer visibility")
            preview_reasons.append(f"{ref['file']} LODGroup PathID {ref['path_id']}: "
                                   f"{visibility} recorded for the preview. Unity camera transitions, "
                                   "cross-fading and culling have not been verified")
        for clip in self.actions:
            if clip.get("encoding") != "packed" and any(b["path"] == "rotation_quaternion" for b in clip["curves"]):
                source = self.refs[clip["id"]]
                preview_reasons.append(f"{source['file']} PathID {source['path_id']}: "
                                       "Legacy quaternion source keys and component curves preserved; "
                                       "Unity runtime interpolation has not been independently compared")
            if any(binding["path"] == "activation" for binding in clip["curves"]):
                source = self.refs[clip["id"]]
                preview_reasons.append(f"{source['file']} PathID {source['path_id']}: "
                                       "GameObject activation maps render visibility and evaluated viewport geometry; "
                                       "Unity runtime activation beyond visual geometry is not verified")
        for mesh_id in dict.fromkeys(renderer["mesh"] for renderer in rendered):
            mesh = self.meshes[mesh_id]
            shading = sorted({kind for channel in mesh.get("blend_shapes", []) for frame in channel["frames"]
                              for kind in ("normal", "tangent") if frame[kind]})
            if shading:
                source = self.refs[mesh_id]
                preview_reasons.append(
                    f"{source['file']} Mesh PathID {source['path_id']}: Blender evaluates blend shape positions "
                    f"and stores source {' and '.join(shading)} deltas as mesh attributes"
                )
        features = {
            "versions": sorted({ref["version"] for ref in self.refs.values()}),
            "shaders": sorted({material["shader"] for material in self.materials.values()}),
            "uv_layers": sorted({uv for mesh in self.meshes.values() for uv in mesh["uvs"]}),
            "images": bool(self.images), "skin": any(item["skin"] for item in rendered),
            "legacy_animation": any(clip.get("encoding") != "packed" for clip in self.actions),
            "packed_animation": any(clip.get("encoding") == "packed" for clip in self.actions),
            "blend_shapes": any(mesh["blend_shapes"] for mesh in self.meshes.values()),
            "line_renderer": any(render.get("line") for render in rendered),
        }
        extended_uvs = {mesh_id: {name: len(rows[0]) for name, rows in self.meshes[mesh_id]["uvs"].items()
                                   if len(rows[0]) > 2} for mesh_id in sorted({item["mesh"] for item in rendered})}
        if extended_uvs := {mesh_id: channels for mesh_id, channels in extended_uvs.items() if channels}:
            features["uv_extra_components"] = extended_uvs
        data = {
            "asset": self.entry, "nodes": list(self.nodes.values()), "meshes": self.meshes,
            "materials": self.materials, "images": self.images, "actions": self.actions,
            "dependencies": self.refs, "edges": self.edges, "features": features,
            "preview_reasons": preview_reasons,
        }
        if self.held_actions:
            data["held_actions"] = self.held_actions
        if self.omitted_source_actions:
            data["omitted_source_actions"] = self.omitted_source_actions
        if self.effects:
            data["effects"] = self.effects
        if lod_groups:
            data["lod_groups"] = lod_groups
        return data


class UnityCache:
    def __init__(self, graph, stage, index_only=False, material_preview=False):
        self.graph = graph
        self.stage = stage
        self.index_only = index_only
        self.material_preview = material_preview
        self.images = {}
        self.component_cache = {}
        self.mesh_streams = {}
        self.used_meshes = set()
        (stage / "images").mkdir()

    def components(self, game_object):
        key = id(game_object)
        if key not in self.component_cache:
            result = []
            for item in self.graph.get(game_object).m_Component:
                pointer = item[1] if isinstance(item, tuple) else item.component
                if pointer:
                    # ClassIDs identify renderers without executing or decoding MonoBehaviour scripts.
                    result.append(self.graph.resolve(pointer))
            if len({id(component) for component in result}) != len(result):
                raise Hold(f"GameObject PathID {game_object.path_id} lists the same Unity component more than once")
            self.component_cache[key] = result
        return self.component_cache[key]

    def has_selected_dependency(self, components, selection):
        graph = self.graph
        kinds = {component.type.name for component in components}
        for component in components:
            kind = component.type.name
            pointers, target = (), ""
            try:
                if selection["Mesh"] and (kind == "SkinnedMeshRenderer" or kind == "MeshFilter" and "MeshRenderer" in kinds):
                    pointers, target = (graph.get(component).m_Mesh,), "Mesh"
                elif selection["AnimationClip"] and kind == "Animation":
                    pointers, target = legacy_clip_pointers(graph.get(component)), "AnimationClip"
                elif selection["AnimationClip"] and kind == "Animator":
                    controller_pointer = graph.get(component).m_Controller
                    if not controller_pointer:
                        continue
                    override, base = controller_assets(graph, controller_pointer)
                    pointers = list(graph.get(base).m_AnimationClips or [])
                    if override is not None:
                        for clip in graph.get(override).m_Clips or []:
                            pointers.extend((clip.m_OriginalClip, clip.m_OverrideClip))
                    target = "AnimationClip"
            except DISCOVERY_READ_ERRORS:
                # The selected package's main conversion reports malformed relationships.
                continue
            for pointer in pointers:
                if not pointer:
                    continue
                try:
                    if id(graph.resolve(pointer, target)) in selection[target]:
                        return True
                except Hold:
                    continue
        return False

    def texture(self, reader):
        uid = self.graph.identity(reader)
        if uid not in self.images:
            texture = self.graph.get(reader)
            stream = texture.m_StreamData
            origin = None
            if self.index_only:
                settings = texture.m_TextureSettings
                u = settings.m_WrapU if settings.m_WrapU is not None else settings.m_WrapMode
                v = settings.m_WrapV if settings.m_WrapV is not None else settings.m_WrapMode
                if stream and stream.path:
                    _, origin = self.graph.stream(reader, stream.path, stream.offset, stream.size)
                self.images[uid] = {"id": uid, "name": texture.m_Name, "wrap": u if u == v else None, "stream": origin}
                return self.images[uid]
            if stream and stream.path:
                texture.image_data, origin = self.graph.stream(reader, stream.path, stream.offset, stream.size)
                texture.m_StreamData = None
            size = [texture.m_Width, texture.m_Height]
            if texture.m_TextureFormat == TextureFormat.RGBAHalf:
                path = self.stage / "images" / f"{uid}.exr"
                write_rgba_half(path, texture, reader)
                alpha_mode = "CHANNEL_PACKED"
            elif texture.m_TextureFormat in {TextureFormat.RGBAFloat, TextureFormat.RGBA64}:
                path = self.stage / "images" / f"{uid}.exr"
                write_rgba_precision(path, texture, reader)
                alpha_mode = "CHANNEL_PACKED"
            else:
                image = texture.image
                if list(image.size) != size or not image.width or not image.height:
                    raise Hold(f"Texture {texture.m_Name!r} did not decode at the source dimensions")
                path = self.stage / "images" / f"{uid}.png"
                image.save(path, format="PNG")
                alpha_mode = "STRAIGHT"
            settings = texture.m_TextureSettings
            wrap_u = settings.m_WrapU if settings.m_WrapU is not None else settings.m_WrapMode
            wrap_v = settings.m_WrapV if settings.m_WrapV is not None else settings.m_WrapMode
            self.images[uid] = {
                "id": uid, "name": texture.m_Name, "path": path.relative_to(self.stage).as_posix(),
                "sha256": file_hash(path), "size": size, "wrap": wrap_u if wrap_u == wrap_v else None,
                "filter": settings.m_FilterMode, "color_space": texture.m_ColorSpace, "stream": origin,
                "alpha_mode": alpha_mode,
            }
        return self.images[uid]

    def atlas_sprite(self, reader, sprite):
        """Decode only proven full-size rectangular bindings, without UnityPy pointer fallback."""
        graph = self.graph
        atlas_reader = graph.resolve(sprite.m_SpriteAtlas, "SpriteAtlas")
        atlas = graph.get(atlas_reader)
        key = sprite.m_RenderDataKey
        rows = [data for candidate, data in atlas.m_RenderDataMap if candidate == key]
        if key is None or len(rows) != 1:
            raise Hold("Sprite render-data key must occur exactly once in its referenced atlas")
        if atlas.m_PackedSprites and sum(
            graph.resolve(pointer, "Sprite") is reader for pointer in atlas.m_PackedSprites
        ) != 1:
            raise Hold("Sprite membership does not match its referenced atlas")
        data = rows[0]
        if atlas.m_IsVariant or data.downscaleMultiplier != 1 or data.secondaryTextures:
            raise Hold("SpriteAtlas variant, rescale or secondary textures are not supported")
        # Only packed rectangles, with no rotation or reserved bits beyond mesh type.
        if (data.settingsRaw & ~64) != 3:
            raise Hold("SpriteAtlas packing is not a supported unrotated rectangle")
        for offset in (data.textureRectOffset, data.atlasRectOffset):
            if offset is not None and (offset.x != 0 or offset.y != 0):
                raise Hold("Trimmed or offset SpriteAtlas rectangles are not supported")
        x, y, w, h = values(data.textureRect, ("x", "y", "width", "height"))
        if (w, h) != (sprite.m_Rect.width, sprite.m_Rect.height) or any(
            v < 0 or v != int(v) for v in (x, y, w, h)
        ) or w == 0 or h == 0:
            raise Hold("SpriteAtlas rectangle is not a full-size integer pixel rectangle")
        x, y, w, h = map(int, (x, y, w, h))

        def load(pointer):
            source = graph.resolve(pointer, "Texture2D")
            info = self.texture(source)
            path = self.stage / info["path"]
            if path.suffix != ".png":
                raise Hold("SpriteAtlas requires a PNG-decodable Texture2D")
            with Image.open(path) as image:
                return source, image.copy()

        source, image = load(data.texture)
        if x + w > image.width or y + h > image.height:
            raise Hold("SpriteAtlas rectangle extends beyond the declared texture")
        # Staged Texture2D PNGs are top-down; Unity SpriteAtlas textureRect is bottom-up.
        box = (x, image.height - y - h, x + w, image.height - y)
        meta = {
            "atlas_id": graph.identity(atlas_reader), "texture_id": graph.identity(source),
            "size": [w, h], "texture_rect": [x, y, w, h],
        }
        result = image.crop(box).convert("RGBA")
        if data.alphaTexture:
            alpha_source, alpha = load(data.alphaTexture)
            if alpha.size != image.size:
                raise Hold("SpriteAtlas separate alpha texture dimensions differ")
            result.putalpha(alpha.crop(box).convert("RGB").getchannel("R"))
            meta["alpha_texture_id"] = graph.identity(alpha_source)
        return result, meta

    def export_file(self, reader):
        graph = self.graph
        entry = graph.object_record(reader, scope=FILE_TYPES[reader.type.name])
        item = graph.get(reader)
        kind = reader.type.name
        if kind == "Texture2D":
            image = self.texture(reader)
            return entry | {
                "staged_file": image["path"], "file_meta": {key: value for key, value in image.items() if key != "path"},
                "status": "FILE",
            }
        suffix = ".png"
        stream = None
        if kind == "AudioClip":
            if item.m_AudioData:
                data = bytes(item.m_AudioData)
            elif item.m_Resource and item.m_Resource.m_Source:
                res = item.m_Resource
                data, stream = graph.stream(reader, res.m_Source, res.m_Offset, res.m_Size)
            else:
                raise Hold("AudioClip has no original payload")
            suffix = audio_suffix(data)
            meta = {"stream": stream, "channels": item.m_Channels, "sample_rate": item.m_Frequency,
                    "seconds": item.m_Length, "subsound_index": item.m_SubsoundIndex}
        elif kind == "Font":
            data = bytes(item.m_FontData)
            signatures = {b"OTTO": ".otf", b"\x00\x01\x00\x00": ".ttf", b"true": ".ttf", b"ttcf": ".ttc"}
            suffix = signatures.get(data[:4])
            if not suffix or len(data) < 12:
                raise Hold("Font has no recognized original font payload")
            meta = {"font_names": item.m_FontNames}
        elif item.m_SpriteAtlas:
            image, meta = self.atlas_sprite(reader, item)
        else:
            # UnityPy's SpriteHelper resolves dependencies on its own and its cache keys
            # omit the serialized file identity. Use only explicit unambiguous references.
            if item.m_AtlasTags:
                raise Hold("SpriteAtlas tags alone do not identify an unambiguous atlas")
            if any(len(items) > 1 for items in (*graph.serialized.values(), *graph.resources.values())):
                raise Hold("Sprite has potentially ambiguous serialized or streamed dependencies")
            source = graph.resolve(item.m_RD.texture, "Texture2D")
            self.texture(source)
            alpha = None
            if item.m_RD.alphaTexture:
                alpha = graph.resolve(item.m_RD.alphaTexture, "Texture2D")
                self.texture(alpha)
            item.assets_file._cache.clear()
            image = item.image
            meta = {"texture_id": graph.identity(source), "size": list(image.size)}
            if alpha:
                meta["alpha_texture_id"] = graph.identity(alpha)
        path = self.stage / "files" / f"{entry['id']}{suffix}"
        if kind == "Sprite":
            image.save(path, format="PNG")
        else:
            path.write_bytes(data)
        meta["sha256"] = file_hash(path)
        return entry | {"staged_file": path.relative_to(self.stage).as_posix(), "file_meta": meta, "status": "FILE"}


def source_action_evidence(spec):
    """Summarize successfully bound source actions without asserting playback."""
    refs = spec["dependencies"]
    nodes = {node["id"]: node for node in spec["nodes"]}
    summaries = []
    for action in [*spec["actions"], *spec.get("held_actions", ())]:
        tracks = []
        held = "hold_reason" in action
        for binding in action["curves"]:
            uid = binding.get("node") or binding["renderer"]
            prop = binding["path"]
            track = {"target": refs[uid], "property": prop}
            if uid in nodes:
                track["target_name"] = nodes[uid]["name"]
            if prop == "activation":
                track["target_game_object"] = refs[nodes[uid]["game_object"]]
                keys = []
                # Repeated identical state samples add no new transition evidence.
                for time, value, *_ in binding["channels"][0]:
                    enabled = bool(value)
                    if not keys or keys[-1][1] != enabled:
                        keys.append([time, enabled])
                track["activation_keys"] = keys
            if held:
                samples = []
                for time in sorted({0., action["duration"] / 2, action["duration"]}):
                    try:
                        value = [channel_sample(channel, time) for channel in binding["channels"]]
                    except ArithmeticError:
                        break
                    if not all(map(math.isfinite, value)):
                        break
                    samples.append({"time_seconds": time, "value": value})
                else:
                    track["authored_samples"] = samples
            tracks.append(track)
        summary = {
            "name": action["name"], "source": refs[action["id"]], "owner": refs[action["owner"]],
            "encoding": action.get("encoding", "legacy"), "duration": action["duration"],
            "sample_rate": action["sample_rate"], "wrap": action["wrap"], "bindings": tracks,
        }
        if held:
            summary.update(playback_validation="not_run", hold_reason=action["hold_reason"],
                           source_loop_settings=action["source_loop_settings"])
            if action.get("owner_component") in refs:
                summary["owner_component"] = refs[action["owner_component"]]
            if action.get("source_generic_root_transform"):
                summary["source_generic_root_transform"] = True
            if unmapped := action.get("unmapped_source_bindings"):
                summary["source_binding_coverage"] = {"proven": len(tracks), "unmapped": len(unmapped)}
                summary["unmapped_source_bindings"] = [
                    item | {"renderer": refs[item["renderer"]]} for item in unmapped
                ]
        summaries.append(summary)
    return summaries


def extract(root, stage, detected, only=None, selected_file=None, *, index_only=False, material_preview=False):
    names = detected["unity-native"] + detected.get("unity-resource", [])
    graph = UnityGraph(root, names)
    cache = UnityCache(graph, stage, index_only, material_preview)
    (stage / "files").mkdir()
    (stage / "specs").mkdir()
    readers = sorted(graph.readers, key=lambda reader: (*graph.sources[reader.assets_file], reader.path_id))
    if selected_file:
        readers = [reader for reader in readers if graph.sources[reader.assets_file][0] == selected_file]
    entries = []
    clip_ids = set()
    traversed = set()
    term = only.casefold() if only else ""

    def selected(entry):
        return not term or term in " ".join([entry["name"], *entry["container"]]).casefold()

    def filter_read_error(reader, exc):
        ref = graph.reference(reader)
        graph.input_diagnostics.append({
            "source": ref["file"], "code": "incomplete_unity_filter_discovery",
            "reason": f"--only could not determine a match for {ref['class']} PathID "
                      f"{ref['path_id']}: {error_text(exc)}",
            "evidence": ref,
        })

    # Find matching object records before selecting roots. Mesh and clip names often
    # differ from the name of the owning GameObject or Animator.
    selection = {"Mesh": set(), "AnimationClip": set()}
    if term:
        for reader in graph.readers:
            kind = reader.type.name
            if kind in selection:
                try:
                    if selected(graph.object_record(reader)):
                        selection[kind].add(id(reader))
                except DISCOVERY_READ_ERRORS as exc:
                    filter_read_error(reader, exc)

    for reader in readers:
        if reader.type.name not in {"Transform", "RectTransform"}:
            continue
        matched = not term
        entry = None
        try:
            trans = graph.get(reader)
            if trans.m_Father:
                continue
            obj_reader = graph.resolve(trans.m_GameObject, "GameObject")
            entry = graph.object_record(obj_reader)
            matched = selected(entry)
            # Complete root discovery includes roots whose first mesh is on a descendant.
            stack = [reader]
            visited = set()
            useful = False
            while stack:
                item = stack.pop()
                if id(item) in visited:
                    raise Hold("Unity Transform hierarchy has a cycle or a duplicate child")
                visited.add(id(item))
                transform = graph.get(item)
                gm = graph.resolve(transform.m_GameObject, "GameObject")
                if not matched:
                    matched = selected(graph.object_record(gm))
                components = cache.components(gm)
                useful |= any(comp.type.name in SELECTABLE_COMPONENTS for comp in components)
                if not matched and any(selection.values()):
                    matched = cache.has_selected_dependency(components, selection)
                stack.extend(graph.resolve(child) for child in transform.m_Children or [])
            if not matched or not useful:
                continue
            traversed.update(visited)
            package = Package(graph, cache, entry)
            spec = package.extract(reader)
            if package.effects:
                entry = entry | {"effects": package.effects}
            if package.lights:
                entry = entry | {"source_lights": package.lights}
            if spec.get("lod_groups"):
                entry = entry | {"lod_groups": spec["lod_groups"]}
            if spec["preview_reasons"]:
                entry = entry | {"preview_reasons": spec["preview_reasons"]}
            if spec.get("omitted_source_actions"):
                entry = entry | {"omitted_source_actions": spec["omitted_source_actions"]}
            clip_ids.update(package.used_clips)
            if package.issues:
                if spec["actions"] or spec.get("held_actions"):
                    entry = entry | {"source_actions": source_action_evidence(spec)}
                entries.append(entry | {"status": "HOLD", "reasons": sorted(set(package.issues)),
                                        "dependencies": spec["dependencies"], "edges": spec["edges"]})
            elif index_only:
                entries.append(entry | {"status": "SOURCE_PASS", "features": spec["features"],
                                        "dependencies": spec["dependencies"], "edges": spec["edges"],
                                        "material_approximations": material_approximations(spec["materials"])})
            else:
                path = stage / "specs" / f"{entry['id']}.json"
                dump(path, spec)
                entries.append(entry | {"status": "BUILD", "spec": path.relative_to(stage).as_posix(),
                                        "features": spec["features"], "dependencies": spec["dependencies"], "edges": spec["edges"],
                                        "material_approximations": material_approximations(spec["materials"]),
                                        "content_sha256": file_hash(path)})
        except Exception as exc:
            if matched:
                fallback = entry or graph.object_record(reader, f"Transform {reader.path_id}")
                entries.append(fallback | {"status": "HOLD", "reasons": [error_text(exc)]})
            elif isinstance(exc, DISCOVERY_READ_ERRORS):
                filter_read_error(reader, exc)
            else:
                raise

    for reader in readers:
        kind = reader.type.name
        if kind not in (FILE_TYPES.keys() | UNSUPPORTED_TYPES.keys() | {"Mesh", "AnimationClip", "GameObject"}):
            continue
        try:
            entry = graph.object_record(reader, scope=FILE_TYPES.get(kind, UNSUPPORTED_TYPES.get(kind)))
            if not selected(entry):
                continue
            if kind in FILE_TYPES:
                entries.append(entry | {"status": "INDEXED"} if index_only else cache.export_file(reader))
            elif kind in UNSUPPORTED_TYPES:
                entries.append(entry | {"status": "HOLD", "reasons": [f"{kind} has no verified adapter"]})
            elif kind == "AnimationClip" and entry["id"] not in clip_ids:
                entries.append(entry | {"status": "HOLD", "reasons": ["No provable binding to a converted asset"]})
            elif index_only and kind == "AnimationClip":
                entries.append(entry | {"status": "INDEXED"})
            elif kind == "Mesh" and entry["id"] not in cache.used_meshes:
                entries.append(entry | {"status": "HOLD", "reasons": ["No verified renderer, material slots or pivot for this mesh"]})
            elif kind == "Mesh" and index_only and term:
                entries.append(entry | {"status": "INDEXED"})
            elif kind == "GameObject":
                comps = cache.components(reader)
                if any(r.type.name in SELECTABLE_COMPONENTS for r in comps) and not any(
                    id(r) in traversed for r in comps if r.type.name in {"Transform", "RectTransform"}
                ):
                    kind = "Renderer" if any(r.type.name in SELECTABLE_COMPONENTS - {"Light"} for r in comps) else "Light"
                    entries.append(entry | {"status": "HOLD", "reasons": [f"{kind} is outside a verified Transform hierarchy"]})
        except Exception as exc:
            fallback = graph.object_record(reader, f"{kind} {reader.path_id}", FILE_TYPES.get(kind))
            entries.append(fallback | {"status": "HOLD", "reasons": [error_text(exc)]})

    return {
        "entries": sorted(entries, key=lambda entry: (entry["category"], entry["name"].casefold(), entry["id"])),
        "inventory": dict(Counter(reader.type.name for reader in readers)),
        "unity_versions": sorted({str(serial.unity_version) for serial in graph.sources}),
        "errors": graph.errors,
        "input_diagnostics": [item for item in graph.input_diagnostics
                              if not selected_file or item["source"] == selected_file],
    }
