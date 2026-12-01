"""Per-user Docker sandbox for hosted scripts.

Every hosted script runs in its own throw-away container that sees ONLY that
user's folder (mounted at /app). The host's .env, app.py, database, B2
credentials, other users' folders and the Docker socket are never mounted and
no host environment variable is passed in.

Optional: enabled only with SANDBOX_MODE=docker (then fail-closed if Docker is missing).
"""
import hashlib
import logging
import os
import re
import shutil
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)

PY_IMAGE = os.getenv("SANDBOX_PY_IMAGE", "python:3.12-slim")
NODE_IMAGE = os.getenv("SANDBOX_NODE_IMAGE", "node:20-slim")
MODE = os.getenv("SANDBOX_MODE", "off").lower()  # "off" = run on host (cleaned env), "docker" = per-user container
NETWORK = os.getenv("SANDBOX_NETWORK", "bridge")  # "none" = no internet at all
LABEL = "mkhost=1"
ENTRY = Path(__file__).with_name("sandbox_entry.py").resolve()
_SAFE_NAME = re.compile(r"^[A-Za-z0-9._\- ]{1,128}$")


def available():
    if shutil.which("docker") is None:
        return False
    try:
        return subprocess.run(["docker", "info"], capture_output=True, timeout=15).returncode == 0
    except Exception:
        return False


def valid_filename(name):
    """Reject anything that is not a plain file name (no path separators / traversal)."""
    return bool(name) and name == Path(name).name and name not in (".", "..") and bool(_SAFE_NAME.match(name))


def container_name(user_id, file_name):
    return f"mkhost-{int(user_id)}-{hashlib.sha1(file_name.encode()).hexdigest()[:10]}"


def _uid(user_id):
    """Unique unprivileged uid per user when the bot runs as root, else the bot's own uid."""
    if hasattr(os, "getuid") and os.getuid() == 0:
        return 100000 + (int(user_id) % 900000)
    return os.getuid() if hasattr(os, "getuid") else 65534


def prepare_folder(user_id, folder):
    """Make the folder owned by this user's uid only (best effort) so other users' uids cannot touch it."""
    folder = Path(folder)
    uid = _uid(user_id)
    try:
        if os.getuid() == 0:
            for p in [folder, *folder.rglob("*")]:
                os.chown(p, uid, uid, follow_symlinks=False)
        os.chmod(folder, 0o700)
    except Exception:
        logger.exception("prepare_folder failed")
    return uid


def build_command(user_id, file_name, folder, ext, premium=False, admin=False):
    uid = _uid(user_id)
    mem = os.getenv("SANDBOX_MEM_PREMIUM", "512m") if (premium or admin) else os.getenv("SANDBOX_MEM_FREE", "256m")
    cpus = os.getenv("SANDBOX_CPU_PREMIUM", "1.0") if (premium or admin) else os.getenv("SANDBOX_CPU_FREE", "0.5")
    cmd = [
        "docker", "run", "--rm", "--init",
        "--name", container_name(user_id, file_name),
        "--label", LABEL, "--label", f"mkhost.user={int(user_id)}",
        "--user", f"{uid}:{uid}",
        "--read-only", "--tmpfs", "/tmp:rw,size=128m",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--pids-limit", "128", "--memory", mem, "--memory-swap", mem, "--cpus", cpus,
        "--ulimit", "nofile=1024:1024", "--ulimit", "fsize=268435456",
        "--network", NETWORK,
        "-v", f"{Path(folder).resolve()}:/app:rw",
        "-w", "/app",
        "-e", "HOME=/app", "-e", "PYTHONUSERBASE=/app/.local",
        "-e", "PYTHONUNBUFFERED=1", "-e", "PIP_CACHE_DIR=/tmp/pipcache",
    ]
    if ext == ".py":
        cmd += ["-v", f"{ENTRY}:/sandbox/entry.py:ro", PY_IMAGE, "python", "-u", "/sandbox/entry.py", f"/app/{file_name}"]
    else:
        cmd += [NODE_IMAGE, "node", f"/app/{file_name}"]
    return cmd


def stop(user_id, file_name):
    """Force-remove the container (also kills everything inside it)."""
    try:
        subprocess.run(["docker", "rm", "-f", container_name(user_id, file_name)], capture_output=True, timeout=30)
    except Exception:
        logger.exception("sandbox stop failed")


def cleanup_all():
    """Remove leftover containers from a previous bot run."""
    try:
        ids = subprocess.run(["docker", "ps", "-aq", "--filter", f"label={LABEL}"],
                             capture_output=True, text=True, timeout=30).stdout.split()
        if ids:
            subprocess.run(["docker", "rm", "-f", *ids], capture_output=True, timeout=60)
    except Exception:
        pass


def ensure_images():
    for img in (PY_IMAGE, NODE_IMAGE):
        try:
            if subprocess.run(["docker", "image", "inspect", img], capture_output=True).returncode != 0:
                subprocess.run(["docker", "pull", img], capture_output=True, timeout=900)
        except Exception:
            logger.exception("image pull failed: %s", img)


def harden_host(base_dir):
    """Lock the bot's own files so no other OS user can read them."""
    base = Path(base_dir)
    for p, mode in ((base / ".env", 0o600), (base.parent / ".env", 0o600),
                    (base / "inf", 0o700), (base / "upload_bots", 0o700)):
        try:
            if p.exists():
                os.chmod(p, mode)
        except Exception:
            pass
