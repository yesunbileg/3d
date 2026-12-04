"""Run the regression suite and register only verified build recipes."""
import argparse
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.etree import ElementTree

from gametoblend.cli import DEFAULT_DB
from gametoblend.common import file_hash
from gametoblend.isolation import PROJECT
from gametoblend.learning import Experience, METHODS
from gametoblend.pipeline import revision, toolchain


def qualify(db):
    tools, rev = toolchain(), revision()
    root = Path(__file__).parent
    evidence = {}
    with tempfile.TemporaryDirectory() as directory:
        report = Path(directory) / "pytest.xml"
        subprocess.run([sys.executable, "-m", "pytest", "-q", "--junitxml", report], cwd=PROJECT, check=True)
        if rev != revision() or tools != toolchain():
            raise RuntimeError("The recipe source or toolchain changed during qualification")
        cases = {test.attrib["name"]: test for test in ElementTree.parse(report).iter("testcase")}

        def require_pass(name):
            case = cases.get(name)
            if case is None or any(child.tag in {"error", "failure", "skipped"} for child in case):
                raise RuntimeError(f"No passing qualification result for {name}")

        surface_tests = (
            "test_compiled_cutout_uses_texture_alpha_times_tint_after_reload",
            "test_compiled_rgba_half_keeps_extended_range_in_packed_texture",
            "test_preview_uses_enabled_mesh_bounds_and_preserves_source_pivot",
            "test_blend_shape_shading_deltas_use_preview_status",
            "test_morph_only_unresolved_bone_hash_is_hold",
            "test_legacy_quaternion_sign_jump_is_hold",
        )
        for name in surface_tests:
            require_pass(name)
        for recipe in METHODS:
            round_trips = [f"{name}[{recipe}]" for name in (
                "test_unity_round_trip",
                "test_legacy_quaternion_rotation_after_append",
                "test_packed_clip_and_in_between_shapes_play_after_reopen",
                "test_morph_only_renderer_playback",
                "test_streamed_polynomial_snap_survives_blender_reload",
                "test_effect_line_round_trip_and_hold_report",
                "test_activation_playback",
                "test_unmapped_material_textures_are_packed_without_guessing_shader",
            )]
            for name in round_trips:
                require_pass(name)
            evidence[recipe] = {
                "test": round_trips[0],
                "required_tests": round_trips + list(surface_tests),
                "fixture_sha256": file_hash(root / "fixture.py"),
                "tests_sha256": file_hash(root / "test_pipeline.py"),
                "extended_tests_sha256": {name: file_hash(root / name)
                                          for name in ("test_packed_animation.py", "test_effects.py", "test_activation.py")},
                "junit_sha256": file_hash(report),
                "verified": [
                    "source_graph", "packed_images", "skin_weights", "action_playback", "packed_action_playback", "legacy_quaternion_append_preview",
                    "streamed_polynomial_endpoints", "euler_rotation_order",
                    "blend_shape_playback", "morph_only_renderer", "blend_shape_shading_preview", "preview_center", "source_pivot",
                    "source_activation_state", "static_viewport_visibility", "render_and_viewport_visibility_activation_preview", "activation_append_playback",
                    "opacity_mapping", "rgba_half", "unmapped_source_textures",
                    "line_renderer", "hold_routing",
                ],
            }
    Experience(db).qualify(tools, rev, evidence)
    print(f"Qualified {len(evidence)} recipes for {tools} ({rev})")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default=DEFAULT_DB, type=Path)
    qualify(parser.parse_args().db)
