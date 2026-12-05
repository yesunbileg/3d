"""Opt-in Blender add-on for remapping native GameToBlend NLA to a new scene rate."""
import math
import re

import bpy


bl_info = {
    "name": "GameToBlend Native Collection Timing",
    "category": "Animation",
    "version": (1, 0, 0),
    "blender": (4, 3, 0),
}
TIMEBASE = "gametoblend_native_timebase"
ORIGIN = 1.


def note_native_timebase(collection, fps, fps_base=1.):
    if not all(math.isfinite(n) and n > 0. for n in (fps, fps_base)):
        raise ValueError("GameToBlend export frame rate must be positive and finite")
    collection[TIMEBASE] = {"version": 1, "source_fps": fps, "source_fps_base": fps_base,
                            "current_effective_fps": fps / fps_base, "zero_seconds_frame": ORIGIN}


def descendants(collection):
    yield collection
    for child in collection.children:
        yield from descendants(child)


def _timing_owners(collection, scene):
    scene_collections = list(descendants(scene.collection))
    if collection not in scene_collections:
        raise ValueError("Append the Collection as local editable data before adapting its timing")
    subtree = set(descendants(collection))
    if (any(scene_collections.count(child) != 1 for child in subtree)
            or any(other != scene and not subtree.isdisjoint(descendants(other.collection)) for other in bpy.data.scenes)):
        raise ValueError("Collection data is reused elsewhere; append an independent copy")
    objects = set(collection.all_objects)
    if any(obj.instance_collection in subtree for obj in bpy.data.objects):
        raise ValueError("Instanced collections are not retimed; append an independent editable copy")
    owners = set(objects)
    for obj in objects:
        if obj.library or not set(obj.users_collection) <= subtree:
            raise ValueError(f"{obj.name!r} is shared outside the Collection; append an independent copy")
        data = getattr(obj, "data", None)
        key = getattr(data, "shape_keys", None)
        if key:
            if key.library or any(user not in objects for user in bpy.data.objects if user.data == data):
                raise ValueError(f"Shape keys on {obj.name!r} are shared outside the Collection")
            owners.add(key)
    return owners


def _set_curve_frames(curve, points, scale):
    for key, (frame, left, right) in zip(curve.keyframe_points, points, strict=True):
        key.co.x = ORIGIN + (frame - ORIGIN) * scale
        key.handle_left.x = ORIGIN + (left - ORIGIN) * scale
        key.handle_right.x = ORIGIN + (right - ORIGIN) * scale
    curve.update()


def retime_collection(collection, scene):
    """Change only NLA time mapping on a local native Collection, not Action keys."""
    meta = collection.get(TIMEBASE)
    if (collection.library or not hasattr(meta, "get") or meta.get("version") != 1
            or meta.get("zero_seconds_frame") != ORIGIN):
        raise ValueError("Select a local native GameToBlend Collection with timing metadata (not an FBX preview)")
    current = meta.get("current_effective_fps", 0.)
    scene_rate = scene.render.fps / scene.render.fps_base
    if not all(isinstance(n, (int, float)) and math.isfinite(n) and n > 0. for n in (current, scene_rate)):
        raise ValueError("Current and destination frame rates must be positive and finite")
    if math.isclose(scene_rate, current, rel_tol=1e-7):
        return 0
    ratio = scene_rate / current
    plans = []
    max_frame = bpy.types.Scene.bl_rna.properties["frame_end"].hard_max
    owners = _timing_owners(collection, scene)
    for owner in owners:
        animation = owner.animation_data
        if not animation:
            continue
        for curve in animation.drivers:
            driver = curve.driver
            if (not driver.is_simple_expression or re.search(r"\bframe\b", driver.expression)
                    or any(target.id not in owners for variable in driver.variables for target in variable.targets)):
                raise ValueError(f"{owner.name!r} has an external or frame-dependent driver; retime manually")
        if animation.action or animation.use_tweak_mode:
            raise ValueError(f"{owner.name!r} has an active Action or NLA edit session; use an unedited append")
        for track in animation.nla_tracks:
            if len(track.strips) != 1:
                raise ValueError(f"Modified NLA track {track.name!r}; use an unedited append")
            strip = track.strips[0]
            action = strip.action
            if (strip.type != "CLIP" or action is None or strip.frame_start != ORIGIN
                    or (action.get("unity_role") != "rest_action" and "unity_animation_owner" not in action)
                    or strip.use_animated_influence or strip.blend_in or strip.blend_out):
                raise ValueError(f"Unsupported NLA mapping on {owner.name!r}; use an unedited append")
            if strip.use_animated_time:
                curve = strip.fcurves.find("strip_time")
                if (not strip.use_animated_time_cyclic or strip.frame_end != max_frame or curve is None
                        or len(strip.fcurves) != 1 or len(curve.keyframe_points) != 2
                        or curve.extrapolation != "LINEAR" or len(curve.modifiers)
                        or any(key.interpolation != "LINEAR" for key in curve.keyframe_points)):
                    raise ValueError(f"Unsupported strip-time curve on {owner.name!r}; use an unedited append")
                points = [(key.co.x, key.handle_left.x, key.handle_right.x) for key in curve.keyframe_points]
                if points[0][0] != ORIGIN or not ORIGIN < ORIGIN + (points[1][0] - ORIGIN) * ratio < max_frame:
                    raise ValueError(f"Unrepresentable cyclic scene period on {owner.name!r}")
                plans.append((strip, curve, points, None))
            else:
                new_scale = strip.scale * ratio
                new_end = ORIGIN + (strip.frame_end - ORIGIN) * ratio
                scale_property = bpy.types.NlaStrip.bl_rna.properties["scale"]
                if (strip.fcurves or not scale_property.hard_min <= new_scale <= scale_property.hard_max
                        or not ORIGIN < new_end <= max_frame):
                    raise ValueError(f"Unrepresentable NLA playback range on {owner.name!r}")
                plans.append((strip, None, (strip.scale, strip.frame_end), new_end))

    if not plans:
        raise ValueError("No native GameToBlend NLA animation was found in this Collection")
    applied = []
    try:
        for plan in plans:
            strip, curve, previous, end = plan
            applied.append(plan)
            if curve is not None:
                _set_curve_frames(curve, previous, ratio)
            else:
                strip.scale = previous[0] * ratio
                if not math.isclose(strip.frame_end, end, rel_tol=2e-6, abs_tol=2e-5):
                    raise ValueError(f"Blender could not represent the requested strip scale for {strip.name!r}")
        meta["current_effective_fps"] = scene_rate
    except Exception:
        for strip, curve, previous, _ in reversed(applied):
            if curve is not None:
                _set_curve_frames(curve, previous, 1.)
            else:
                strip.scale = previous[0]
        raise
    return len(plans)


class GTB_OT_retime_collection(bpy.types.Operator):
    bl_idname = "object.gametoblend_retime_collection"
    bl_label = "Adapt GameToBlend Collection to Scene FPS"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        obj = context.active_object
        candidates = [c for c in descendants(context.scene.collection)
                      if obj and TIMEBASE in c and c.all_objects.get(obj.name) == obj]
        if len(candidates) != 1:
            self.report({"ERROR"}, "Select an object inside exactly one local, appended GameToBlend Collection")
            return {"CANCELLED"}
        try:
            count = retime_collection(candidates[0], context.scene)
        except ValueError as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        self.report({"INFO"}, f"Retimed {count} strips" if count else "Collection already matches this scene FPS")
        return {"FINISHED"}


def register():
    bpy.utils.register_class(GTB_OT_retime_collection)


def unregister():
    bpy.utils.unregister_class(GTB_OT_retime_collection)


if __name__ == "__main__":
    register()
