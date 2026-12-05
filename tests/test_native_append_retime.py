from pathlib import Path
import subprocess

from gametoblend.isolation import blender_executable


def test_native_collection_append_retimes_from_seconds(tmp_path):
    blender = blender_executable()
    assert blender is not None, "Set GAMETOBLEND_BLENDER to verify native Append timing"
    subprocess.run([str(blender), "--background", "--factory-startup", "--disable-autoexec",
                    "--python-exit-code", "7", "--python",
                    str(Path(__file__).with_name("probe_native_retime.py")), "--", str(tmp_path)],
                   check=True, timeout=90)
