"""UnityPy adapter. Link source references by serialized file and PathID."""
import math
from collections import Counter, defaultdict
from functools import cached_property
from pathlib import Path, PurePosixPath

import UnityPy
from UnityPy.files import SerializedFile
from UnityPy.helpers.MeshHelper import MeshHandler
from UnityPy.streams import EndianBinaryReader

from .common import Hold, category, data_hash, dump, error_text, file_hash, safe_name
from .materials import material_approximations, plan_material


RENDERERS = {"MeshRenderer", "SkinnedMeshRenderer"}
UNSUPPORTED_RENDERERS = {
    "ParticleSystemRenderer", "SpriteRenderer", "LineRenderer", "TrailRenderer",
    "BillboardRenderer", "TilemapRenderer", "SpriteShapeRenderer", "Terrain",
    "CanvasRenderer", "VisualEffect",
}
FILE_TYPES = {"Texture2D": "Textures", "Sprite": "UI", "Font": "Fonts", "AudioClip": "Audio"}
UNSUPPORTED_TYPES = {"Texture2DArray": "Textures", "Cubemap": "Textures", "TerrainData": "Environments"}

def values(value, names="xyz"):
    if isinstance(value, dict):
        result = [value[key] for key in names]
    else:
        result = [getattr(value, key) for key in names]
    if not all(math.isfinite(item) for item in result):
        raise Hold("Source contains non-finite values")
    return result


def property_map(pairs):
    return {str(getattr(key, "name", key)): value for key, value in (pairs or [])}


def audio_suffix(data):
    if data.startswith(b"RIFF") and data[8:12] == b"WAVE":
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


class UnityGraph:
    def __init__(self, root, names):
        self.env = UnityPy.Environment(path=str(root))
        self.root = root
        self.sources = {}
        self.resources = defaultdict(list)
        self.serialized = defaultdict(list)
        self.readers = []
        self.errors = []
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
        shapes = item.m_Shapes
        if (getattr(shapes, "channels", None) or getattr(shapes, "shapes", None)
                or isinstance(shapes, list) and shapes):
            raise Hold("Mesh uses blend shapes that this method cannot verify")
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
        decoder.process()
        if not decoder.m_Vertices or not item.m_SubMeshes:
            raise Hold("Unity mesh has no vertices or renderable submeshes")
        triangles = decoder.get_triangles()
        size = len(decoder.m_Vertices)
        faces, slots = [], []
        for index, (submesh, group) in enumerate(zip(item.m_SubMeshes, triangles, strict=True)):
            base = getattr(submesh, "baseVertex", None) or 0
            for face in group:
                face = [vertex + base for vertex in face]
                if len(face) != 3 or len(set(face)) != 3 or min(face) < 0 or max(face) >= size:
                    raise Hold("Invalid triangle indices in Unity mesh")
                faces.append(face)
                slots.append(index)
        if not faces:
            raise Hold("Unity mesh has no faces")
        if any(len(layer) != size for layer in (
            decoder.m_Normals, decoder.m_Colors, decoder.m_Tangents,
            *(getattr(decoder, f"m_UV{index}") for index in range(8)),
        ) if layer is not None):
            raise Hold("Mesh attribute length differs from the vertex count")
        self.meshes[uid] = {
            "id": uid, "name": item.m_Name, "vertices": decoder.m_Vertices, "faces": faces,
            "slots": slots, "submeshes": len(triangles), "normals": decoder.m_Normals,
            "colors": decoder.m_Colors, "tangents": decoder.m_Tangents,
            "uvs": {f"UV{index}": getattr(decoder, f"m_UV{index}") for index in range(8)
                    if getattr(decoder, f"m_UV{index}") is not None},
        }
        # Keep skin data available to each renderer sharing the source mesh.
        bind = []
        for matrix in item.m_BindPose or []:
            bind.append([values(matrix, [f"e{row}{col}" for col in range(4)]) for row in range(4)])
        variable = item.m_VariableBoneCountWeights
        self.meshes[uid]["skin_data"] = {
            "bind": bind, "indices": decoder.m_BoneIndices, "weights": decoder.m_BoneWeights,
            "variable_influences": bool(variable and variable.m_Data),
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
        properties = material.m_SavedProperties
        floats = property_map(properties.m_Floats)
        ints = property_map(properties.m_Ints)
        colors = {key: values(value, "rgba") for key, value in property_map(properties.m_Colors).items()}
        texenvs = property_map(properties.m_TexEnvs)
        keywords = material.m_ValidKeywords or material.m_ShaderKeywords or []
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
            resolve_texture=resolve_texture,
        )

    def visit(self, reader, parent=None, active=True):
        item = self.graph.get(reader)
        uid = self.graph.identity(reader)
        if uid in self.nodes:
            raise Hold("Unity Transform hierarchy has a repeated node or cycle")
        game_object, gid = self.target(reader, "game_object", item.m_GameObject, "GameObject")
        obj = self.graph.get(game_object)
        components = self.cache.components(game_object)
        matched = [ref for ref in components if ref.type.name in {"Transform", "RectTransform"}]
        if matched != [reader]:
            raise Hold(f"GameObject {obj.m_Name!r} has an invalid Transform binding")
        node = {
            "id": uid, "game_object": gid, "name": obj.m_Name,
            "parent": parent, "position": values(item.m_LocalPosition),
            "rotation": values(item.m_LocalRotation, "xyzw"), "scale": values(item.m_LocalScale),
            "active": bool(active and obj.m_IsActive), "renderers": [],
        }
        self.nodes[uid] = node
        for comp in components:
            kind = comp.type.name
            if kind in RENDERERS:
                self.link(game_object, "renderer", comp)
                try:
                    self.renderer(comp, node, components)
                except Exception as exc:
                    self.issues.append(f"{obj.m_Name} {kind}: {error_text(exc)}")
            elif kind in {"Animation", "Animator"}:
                self.link(game_object, "animation_component", comp)
                (self.animators if kind == "Animator" else self.legacy).append((comp, uid))
            elif kind in UNSUPPORTED_RENDERERS or kind == "LODGroup":
                self.issues.append(f"{obj.m_Name} uses {kind}")
        for child in item.m_Children or []:
            child_reader, child_id = self.target(reader, "child", child)
            actual_parent = self.graph.resolve(self.graph.get(child_reader).m_Father)
            if child_reader.type.name not in {"Transform", "RectTransform"} or actual_parent != reader:
                raise Hold("Unity child link disagrees with the source parent")
            self.visit(child_reader, uid, node["active"])

    def renderer(self, reader, node, components):
        obj = self.graph.get(reader)
        batch = getattr(obj, "m_StaticBatchInfo", None)
        if ((batch and batch.subMeshCount) or getattr(obj, "m_SubsetIndices", None)
                or getattr(obj, "m_AdditionalVertexStreams", None) or getattr(obj, "m_EnlightenVertexStream", None)):
            raise Hold("Renderer uses static batching or additional vertex streams")
        if reader.type.name == "MeshRenderer":
            filters = [item for item in components if item.type.name == "MeshFilter"]
            if len(filters) != 1:
                raise Hold("MeshRenderer has no unique MeshFilter")
            owner = filters[0]
            self.link(reader, "mesh_filter", owner)
        else:
            owner = reader
        source_mesh, mesh_id = self.target(owner, "mesh", self.graph.get(owner).m_Mesh, "Mesh")
        self.cache.used_meshes.add(mesh_id)
        mesh = self.mesh(source_mesh)
        materials = []
        if len(obj.m_Materials) != mesh["submeshes"]:
            raise Hold("Material slot count differs from Unity submesh count")
        for index, pointer in enumerate(obj.m_Materials):
            material, mid = self.target(reader, f"material[{index}]", pointer, "Material")
            self.material(material)
            converted = self.materials[mid]
            emission = converted["emission"]
            has_texture = (converted["base"] or converted["normal"] or converted["metallic_map"]
                           or (emission and emission["texture"]))
            if has_texture and "UV0" not in mesh["uvs"]:
                raise Hold("A textured material has no source UV0 layer")
            materials.append(mid)
        skin = None
        if reader.type.name == "SkinnedMeshRenderer":
            bone_ids = [
                self.target(reader, f"bone[{index}]", bone, "Transform")[1]
                for index, bone in enumerate(obj.m_Bones)
            ]
            root_bone = getattr(obj, "m_RootBone", None)
            if root_bone:
                self.target(reader, "root_bone", root_bone, "Transform")
            data = mesh["skin_data"]
            if data["variable_influences"]:
                raise Hold("Mesh uses a variable bone influence stream")
            if not bone_ids or len(set(bone_ids)) != len(bone_ids) or len(data["bind"]) != len(bone_ids):
                raise Hold("Skinned mesh has incomplete bind poses or bone pointers")
            count = len(mesh["vertices"])
            if len(data["weights"] or []) != count or len(data["indices"] or []) != count:
                raise Hold("Skinned mesh has incomplete vertex weights")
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
            "id": self.graph.identity(reader), "mesh": mesh_id, "materials": materials,
            "enabled": bool(obj.m_Enabled and node["active"]), "skin": skin,
        })

    def original_animations(self):
        for comp, node in self.animators:
            try:
                obj = self.graph.get(comp)
                if obj.m_Controller:
                    reader, _ = self.target(comp, "controller", obj.m_Controller)
                    controller = self.graph.get(reader)
                    if reader.type.name == "AnimatorOverrideController":
                        for item in controller.m_Clips:
                            for field in ("m_OriginalClip", "m_OverrideClip"):
                                clip = getattr(item, field)
                                if clip:
                                    _, clip_id = self.target(reader, field, clip, "AnimationClip")
                                    self.used_clips.add(clip_id)
                        reader, _ = self.target(reader, "base_controller", controller.m_Controller)
                        controller = self.graph.get(reader)
                    for clip in getattr(controller, "m_AnimationClips", []):
                        _, clip_id = self.target(reader, "controller_clip", clip, "AnimationClip")
                        self.used_clips.add(clip_id)
                    self.issues.append("Mecanim controller requires AssetStudio FBX recovery and manual validation")
                if obj.m_Avatar:
                    self.target(comp, "avatar", obj.m_Avatar, "Avatar")
                if obj.m_HasTransformHierarchy is False:
                    self.issues.append("Animator uses an optimized Transform hierarchy")
            except Exception as exc:
                self.issues.append(f"Animator: {error_text(exc)}")
        for comp, node in self.legacy:
            try:
                obj = self.graph.get(comp)
                clips = {}
                for pointer in [obj.m_Animation, *obj.m_Animations]:
                    if pointer:
                        clip = self.graph.resolve(pointer, "AnimationClip")
                        clips[self.graph.identity(clip)] = clip
                for reader in (clips[uid] for uid in sorted(clips)):
                    clip_id = self.link(comp, "legacy_clip", reader)
                    self.used_clips.add(clip_id)
                    self.action(reader, clip_id, node)
            except Exception as exc:
                self.issues.append(f"Animation: {error_text(exc)}")

    def action(self, reader, clip_id, root_id):
        clip = self.graph.get(reader)
        unsupported = (
            "m_RotationCurves", "m_CompressedRotationCurves", "m_EulerCurves",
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
        for prop, curves in (("location", raw["m_PositionCurves"]), ("scale", raw["m_ScaleCurves"])):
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
                    keys.append([time, values(sample["value"]), values(sample["inSlope"]), values(sample["outSlope"])])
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
            "curves": [{"node": node, "path": prop, "keys": keys} for (node, prop), keys in bindings.items()],
        })

    def extract(self, root):
        game_object = self.graph.resolve(self.graph.get(root).m_GameObject, "GameObject")
        self.link(game_object, "transform", root)
        self.visit(root)
        self.original_animations()
        rendered = [render for node in self.nodes.values() for render in node["renderers"]]
        for renderer in rendered:
            skin = renderer["skin"]
            if skin and not set(skin["bones"]) <= self.nodes.keys():
                self.issues.append("Skin bones reference Transforms outside this asset")
        if not rendered and not self.issues:
            self.issues.append("No reconstructable source mesh")
        features = {
            "versions": sorted({ref["version"] for ref in self.refs.values()}),
            "shaders": sorted({material["shader"] for material in self.materials.values()}),
            "uv_layers": sorted({uv for mesh in self.meshes.values() for uv in mesh["uvs"]}),
            "images": bool(self.images), "skin": any(item["skin"] for item in rendered),
            "legacy_animation": bool(self.actions),
        }
        data = {
            "asset": self.entry, "nodes": list(self.nodes.values()), "meshes": self.meshes,
            "materials": self.materials, "images": self.images, "actions": self.actions,
            "dependencies": self.refs, "edges": self.edges, "features": features,
        }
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
            self.component_cache[key] = result
        return self.component_cache[key]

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
            image = texture.image
            if image.size != (texture.m_Width, texture.m_Height) or not image.width or not image.height:
                raise Hold(f"Texture {texture.m_Name!r} did not decode at the source dimensions")
            path = self.stage / "images" / f"{uid}.png"
            image.save(path, format="PNG")
            settings = texture.m_TextureSettings
            wrap_u = settings.m_WrapU if settings.m_WrapU is not None else settings.m_WrapMode
            wrap_v = settings.m_WrapV if settings.m_WrapV is not None else settings.m_WrapMode
            self.images[uid] = {
                "id": uid, "name": texture.m_Name, "path": path.relative_to(self.stage).as_posix(),
                "sha256": file_hash(path), "size": list(image.size), "wrap": wrap_u if wrap_u == wrap_v else None,
                "filter": settings.m_FilterMode, "color_space": texture.m_ColorSpace, "stream": origin,
            }
        return self.images[uid]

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
        else:
            # UnityPy's SpriteHelper resolves dependencies on its own and its cache keys
            # omit the serialized file identity. Use only explicit unambiguous references.
            if item.m_SpriteAtlas or item.m_AtlasTags:
                raise Hold("SpriteAtlas-exported sprites require atlas binding validation")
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

    def selected(entry):
        return not only or only.casefold() in " ".join([entry["name"], *entry["container"]]).casefold()

    for reader in readers:
        if reader.type.name not in {"Transform", "RectTransform"}:
            continue
        try:
            trans = graph.get(reader)
            if trans.m_Father:
                continue
            obj_reader = graph.resolve(trans.m_GameObject, "GameObject")
            entry = graph.object_record(obj_reader)
            if not selected(entry):
                continue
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
                components = cache.components(gm)
                useful |= bool({r.type.name for r in components} & (RENDERERS | UNSUPPORTED_RENDERERS))
                stack.extend(graph.resolve(child) for child in transform.m_Children or [])
                traversed.add(id(item))
            if not useful:
                continue
            package = Package(graph, cache, entry)
            spec = package.extract(reader)
            clip_ids.update(package.used_clips)
            if package.issues:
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
            fallback = graph.object_record(reader, f"Transform {reader.path_id}")
            entries.append(fallback | {"status": "HOLD", "reasons": [error_text(exc)]})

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
            elif kind == "GameObject":
                comps = cache.components(reader)
                if any(r.type.name in RENDERERS | UNSUPPORTED_RENDERERS for r in comps) and not any(
                    id(r) in traversed for r in comps if r.type.name in {"Transform", "RectTransform"}
                ):
                    entries.append(entry | {"status": "HOLD", "reasons": ["Renderer is outside a verified Transform hierarchy"]})
        except Exception as exc:
            fallback = graph.object_record(reader, f"{kind} {reader.path_id}", FILE_TYPES.get(kind))
            entries.append(fallback | {"status": "HOLD", "reasons": [error_text(exc)]})

    return {
        "entries": sorted(entries, key=lambda entry: (entry["category"], entry["name"].casefold(), entry["id"])),
        "inventory": dict(Counter(reader.type.name for reader in readers)),
        "unity_versions": sorted({str(serial.unity_version) for serial in graph.sources}),
        "errors": graph.errors,
    }
