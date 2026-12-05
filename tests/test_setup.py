"""Offline regression for the Unity tool installer's pinned script."""
import os
from pathlib import Path
import shutil
import subprocess


def test_setup_rejects_altered_dotnet_installer(tmp_path):
    root = tmp_path / "checkout"
    (root / "bin").mkdir(parents=True)
    setup = root / "bin/setup"
    shutil.copyfile(Path(__file__).resolve().parents[1] / "bin/setup", setup)

    mocks = tmp_path / "mocks"
    mocks.mkdir()

    def stub(name, script):
        command = mocks / name
        command.write_text("#!/bin/sh\nset -eu\n" + script)
        command.chmod(0o755)

    stub("uv", "exit 0\n")
    stub("uname", 'case "$1" in -s) echo Linux;; -m) echo x86_64;; *) exit 2;; esac\n')
    stub("tar", "exit 0\n")
    stub("unzip", 'touch "$GAMETOBLEND_TOOLS/AssetStudioMod/AssetStudioModCLI"\n')
    stub(
        "curl",
        '''while [ "$1" != "-o" ]; do shift; done
case "$2" in
    */dotnet-install.sh) printf '%s\n' 'touch "$SETUP_TEST_MARKER"' > "$2";;
    *) touch "$2";;
esac
''',
    )
    # Only the unrelated, mocked archive downloads opt out of verification.
    # Every other checksum (including dotnet-install.sh) is checked by coreutils.
    sha256sum = shutil.which("sha256sum")
    assert sha256sum is not None
    stub(
        "sha256sum",
        f'''checks=$(cat)
case "$checks" in *dotnet-install.sh*) ;;
    *ripper.tar.xz*studio.zip*) exit 0;;
esac
printf '%s\n' "$checks" | "{sha256sum}" "$@"
''',
    )

    marker = tmp_path / "installer-executed"
    result = subprocess.run(
        ["bash", str(setup), "--unity-tools"],
        env={
            **os.environ,
            "PATH": f"{mocks}{os.pathsep}{os.environ['PATH']}",
            "GAMETOBLEND_TOOLS": str(tmp_path / "tools"),
            "SETUP_TEST_MARKER": str(marker),
        },
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert not marker.exists(), "Downloaded installer ran before verification"
    assert result.returncode != 0
    assert "dotnet-install.sh: FAILED" in result.stdout
