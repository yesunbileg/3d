import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path


PROJECT = Path(__file__).resolve().parent.parent
SYSTEM_MOUNTS = ("/usr", "/etc/ld.so.cache", "/etc/alternatives", "/etc/fonts")
TOOL_DIR = Path(os.environ.get("GAMETOBLEND_TOOLS", "/workspace/tools")).resolve()


def blender_executable():
    configured = os.environ.get("GAMETOBLEND_BLENDER")
    executable = shutil.which(configured or "blender")
    if configured and not executable:
        raise RuntimeError(f"Configured Blender executable is unavailable: {configured}")
    return Path(executable).resolve() if executable else None


def worker(command, staging, log, *, source=None, extras=(), timeout=900):
    """Run file decoders with a read-only source and a private writable staging area."""
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise RuntimeError("bubblewrap (bwrap) is required to isolate asset workers on Linux")
    args = [
        bwrap, "--unshare-all", "--die-with-parent", "--clearenv",
        "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
        "--setenv", "HOME", "/tmp", "--setenv", "PATH", "/usr/bin:/bin",
        "--setenv", "LANG", "C.UTF-8", "--setenv", "PYTHONUTF8", "1",
        "--setenv", "PYTHONDONTWRITEBYTECODE", "1",
        "--setenv", "OMP_NUM_THREADS", "2", "--setenv", "OPENBLAS_NUM_THREADS", "1",
        "--setenv", "DOTNET_CLI_TELEMETRY_OPTOUT", "1",
        "--setenv", "DOTNET_ROOT", str(TOOL_DIR / "dotnet"),
    ]
    mounts = [Path(p) for p in SYSTEM_MOUNTS]
    mounts.extend((Path(__file__).resolve().parent, Path(sys.prefix), Path(sys.base_prefix)))
    mounts.extend(Path(p).resolve() for p in extras)
    for path in dict.fromkeys(mounts):
        if path.exists() and path != Path("/usr") and path.is_relative_to("/usr"):
            continue
        if path.exists():
            args.extend(("--ro-bind", str(path), str(path)))
    for directory in ("/bin", "/sbin", "/lib", "/lib64"):
        if os.path.islink(directory):
            args.extend(("--symlink", os.readlink(directory), directory))
        elif Path(directory).exists():
            args.extend(("--ro-bind", directory, directory))
    args.extend(("--bind", str(staging), str(staging), "--chdir", str(staging)))
    if source:
        args.extend(("--ro-bind", str(source), "/game-input"))
    args.extend(("--", *map(str, command)))

    with log.open("w", encoding="utf-8") as output:
        proc = subprocess.Popen(args, stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            return proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            output.write(f"\nWorker exceeded {timeout} seconds.\n")
            return 124
        except BaseException:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
            raise


def check_isolation(staging, *, source=None, extras=()):
    log = staging / "isolation-check.log"
    status = worker([sys.executable, "-c", "pass"], staging, log, source=source, extras=extras, timeout=15)
    if status:
        detail = log.read_text(errors="replace").strip()[-1200:]
        raise RuntimeError(f"Asset worker isolation could not start (exit {status}). {detail}")
