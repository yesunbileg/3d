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
        for recipe in METHODS:
            name = f"test_unity_round_trip[{recipe}]"
            case = cases.get(name)
            if case is None or any(child.tag in {"error", "failure", "skipped"} for child in case):
                raise RuntimeError(f"No passing qualification result for {recipe}")
            evidence[recipe] = {
                "test": name,
                "fixture_sha256": file_hash(root / "fixture.py"),
                "tests_sha256": file_hash(root / "test_pipeline.py"),
                "junit_sha256": file_hash(report),
                "verified": ["source_graph", "packed_images", "skin_weights", "action_playback", "hold_routing"],
            }
    Experience(db).qualify(tools, rev, evidence)
    print(f"Qualified {len(evidence)} recipes for {tools} ({rev})")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default=DEFAULT_DB, type=Path)
    qualify(parser.parse_args().db)
