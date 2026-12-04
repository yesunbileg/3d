"""Decode Unity's serialized scalar animation channels and morph targets."""
import math
import struct
from bisect import bisect_right

from .common import Hold


TRANSFORM_BINDINGS = {1: ("location", 3), 2: ("rotation_quaternion", 4), 3: ("scale", 3), 4: ("rotation_euler", 3)}
STREAM_SENTINEL = -3.4028234663852886e38


def streamed_curves(stream, count):
    curves = [[] for _ in range(count)]
    before = {}
    if not stream:
        return curves, before
    if getattr(stream, "discreteCurveCount", 0):
        raise Hold("Packed clip contains discrete streamed channels")
    words = stream.data or []
    payload = struct.pack(f"<{len(words)}I", *words)
    offset = 0
    last_time = -math.inf
    while offset < len(payload):
        if len(payload) - offset < 8:
            raise Hold("Packed streamed frame header is incomplete")
        time, size = struct.unpack_from("<fi", payload, offset)
        offset += 8
        if time < last_time or math.isnan(time) or size < 0 or size * 20 > len(payload) - offset:
            raise Hold(f"Invalid packed streamed frame at {time:g} s")
        if time == math.inf and size:
            raise Hold("Terminal packed streamed frame contains keys")
        last_time = time
        seen = set()
        for index, a, b, c, value in struct.iter_unpack("<i4f", payload[offset:offset + size * 20]):
            if index in seen or not 0 <= index < count or not all(map(math.isfinite, (a, b, c, value))):
                raise Hold(f"Invalid packed streamed channel {index} at {time:g} s")
            seen.add(index)
            if time in (STREAM_SENTINEL, -math.inf):
                before[index] = value
            else:
                keys = curves[index]
                if keys and time <= keys[-1][0]:
                    raise Hold(f"Duplicate packed streamed key in channel {index} at {time:g} s")
                keys.append((time, a, b, c, value))
        offset += size * 20
    return curves, before


def streamed_keys(raw, initial, index, start):
    keys = []
    if raw and raw[0][0] > start and initial is not None:
        keys.append([start, initial, 0., 0., "CONSTANT", 0.])
    for i, (time, a, b, c, value) in enumerate(raw):
        in_slope = 0.
        jump = 0.
        if i:
            t0, a0, b0, c0, v0 = raw[i - 1]
            delta = time - t0
            if a0 or b0 or c0:
                predicted = ((a0 * delta + b0) * delta + c0) * delta + v0
                if not math.isclose(value, predicted, rel_tol=2e-5, abs_tol=2e-5):
                    jump = value - predicted
                in_slope = (3 * a0 * delta + 2 * b0) * delta + c0
        keys.append([time, value, in_slope, c, "BEZIER" if a or b or c else "CONSTANT", jump])
    if not keys:
        if initial is None:
            raise Hold(f"Missing packed streamed channel {index}")
        keys.append([start, initial, 0., 0., "CONSTANT", 0.])
    return keys


def channel_segment(left, right, time):
    t0, v0, _, outgoing, interpolation, _ = left
    t1, v1, incoming, _, _, jump = right
    duration = t1 - t0
    offset = time - t0
    if interpolation == "CONSTANT":
        return v0, 0.
    if interpolation == "LINEAR":
        slope = (v1 - v0) / duration
        return v0 + offset * slope, slope
    slope_delta = (v1 - jump - v0) / duration
    a = (outgoing + incoming - 2 * slope_delta) / duration ** 2
    b = (3 * slope_delta - 2 * outgoing - incoming) / duration
    return ((a * offset + b) * offset + outgoing) * offset + v0, (3 * a * offset + 2 * b) * offset + outgoing


def channel_sample(keys, time):
    index = bisect_right(keys, time, key=lambda key: key[0]) - 1
    if index < 0:
        return keys[0][1]
    if index == len(keys) - 1:
        return keys[index][1]
    return channel_segment(keys[index], keys[index + 1], time)[0]


def trim_keys(keys, start, stop):
    def at(time):
        idx = bisect_right(keys, time, key=lambda key: key[0]) - 1
        if idx >= 0 and keys[idx][0] == time:
            return list(keys[idx])
        if idx < 0 or idx == len(keys) - 1:
            return [time, keys[max(idx, 0)][1], 0., 0., "CONSTANT", 0.]
        value, slope = channel_segment(keys[idx], keys[idx + 1], time)
        return [time, value, slope, slope, keys[idx][4], 0.]

    # Avoid duplicate Blender key positions when dense sample time only differs by float32 rounding.
    start_value = at(start)
    keys_in_range = [start_value]
    if stop > start:
        margin = 1e-7 * max(1, stop - start)
        first_after = bisect_right(keys, start, key=lambda key: key[0])
        if first_after < len(keys) and keys[first_after][0] - start <= margin:
            start_value[1:] = keys[first_after][1:]
        keys_in_range.extend(list(key) for key in keys if start + margin < key[0] < stop - margin)
        keys_in_range.append(at(stop))
    start_value[5] = 0.
    for key in keys_in_range:
        key[0] -= start
    return keys_in_range


def packed_channels(clip):
    muscle = getattr(clip, "m_MuscleClip", None)
    packed = getattr(getattr(muscle, "m_Clip", None), "data", None)
    if not packed:
        raise Hold("Animation clip has no packed channel data")
    stream, dense, fixed = packed.m_StreamedClip, packed.m_DenseClip, packed.m_ConstantClip
    stream_count = stream.curveCount if stream else 0
    dense_count = dense.m_CurveCount if dense else 0
    constants = (fixed.data or []) if fixed else []
    bindings = getattr(clip.m_ClipBindingConstant, "genericBindings", None) or []
    widths = [TRANSFORM_BINDINGS.get(binding.attribute, (None, 1))[1]
              if (binding.typeID or binding.classID) == 4 else 1 for binding in bindings]
    count = stream_count + dense_count + len(constants)
    if not count or count != sum(widths):
        raise Hold(f"Packed clip contains {count} scalar channels and bindings for {sum(widths)}")
    start, stop = muscle.m_StartTime, muscle.m_StopTime
    if not all(map(math.isfinite, (start, stop))) or start < 0 or stop < start:
        raise Hold(f"Invalid packed clip time range {start:g}–{stop:g} s")
    raw, initial = streamed_curves(stream, stream_count)
    channels = [streamed_keys(keys, initial.get(index), index, start) for index, keys in enumerate(raw)]
    if dense_count:
        data, samples, rate, begin = dense.m_SampleArray, dense.m_FrameCount, dense.m_SampleRate, dense.m_BeginTime
        if (samples < 1 or len(data) != samples * dense_count or not math.isfinite(rate) or rate <= 0
                or not math.isfinite(begin) or not all(map(math.isfinite, data))):
            raise Hold("Invalid packed dense sample storage")
        for index in range(dense_count):
            channels.append([[begin + frame / rate, data[frame * dense_count + index], 0., 0., "LINEAR", 0.]
                             for frame in range(samples)])
    if not all(map(math.isfinite, constants)):
        raise Hold("Packed clip contains non-finite constant channels")
    channels.extend([[start, value, 0., 0., "CONSTANT", 0.]] for value in constants)
    decoded = []
    offset = 0
    for binding, width in zip(bindings, widths, strict=True):
        decoded.append((binding, [trim_keys(keys, start, stop) for keys in channels[offset:offset + width]]))
        offset += width
    return stop - start, decoded


def shape_channels(shapes, vertex_count):
    if not shapes:
        return []
    channels = getattr(shapes, "channels", None)
    if not channels:
        if getattr(shapes, "shapes", None) or isinstance(shapes, list) and shapes:
            raise Hold("Mesh uses blend shapes without channel metadata")
        return []
    frames, weights, vertices = shapes.shapes, shapes.fullWeights, shapes.vertices
    if len(frames) != len(weights):
        raise Hold("Blend shape frame and weight counts differ")
    decoded = []
    names, hashes = set(), set()
    for channel in channels:
        name, key = channel.name, channel.nameHash & 0xffffffff
        first, count = channel.frameIndex, channel.frameCount
        if not name or name in names or key in hashes or count < 1 or not 0 <= first <= len(frames) - count:
            raise Hold(f"Invalid or duplicate blend shape channel {name!r}")
        names.add(name)
        hashes.add(key)
        expected = []
        previous = 0.
        for index in range(first, first + count):
            frame, weight = frames[index], weights[index]
            start, size = frame.firstVertex, frame.vertexCount
            if not math.isfinite(weight) or weight <= previous or not 0 <= start <= len(vertices) - size:
                raise Hold(f"Invalid blend shape frame {name!r} at weight {weight:g}")
            previous = weight
            seen = set()
            deltas = []
            for vertex in vertices[start:start + size]:
                if not 0 <= vertex.index < vertex_count or vertex.index in seen:
                    raise Hold(f"Invalid blend shape vertex {vertex.index} for {name!r} at weight {weight:g}")
                seen.add(vertex.index)
                vectors = [[d.x, d.y, d.z] for d in (vertex.vertex, vertex.normal, vertex.tangent)]
                if not all(math.isfinite(value) for vector in vectors for value in vector):
                    raise Hold(f"Non-finite blend shape deltas for {name!r} at vertex {vertex.index}")
                deltas.append([vertex.index, *vectors])
            expected.append({"weight": weight, "deltas": deltas, "normal": frame.hasNormals, "tangent": frame.hasTangents})
        decoded.append({"name": name, "hash": key, "frames": expected})
    return decoded
