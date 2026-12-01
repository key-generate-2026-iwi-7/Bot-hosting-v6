"""Runs INSIDE the sandbox container (never on the host).
Installs the user's requirements and missing imports into /app/.local, then runs the script."""
import ast, importlib.util, os, runpy, subprocess, sys
from pathlib import Path

IMPORT_TO_PIP = {'telebot': 'pyTelegramBotAPI', 'PIL': 'pillow', 'bs4': 'beautifulsoup4', 'cv2': 'opencv-python-headless', 'yaml': 'pyyaml', 'dotenv': 'python-dotenv', 'telegram': 'python-telegram-bot', 'sklearn': 'scikit-learn', 'Crypto': 'pycryptodome', 'dateutil': 'python-dateutil', 'serial': 'pyserial', 'jwt': 'pyjwt', 'fitz': 'pymupdf', 'google': 'google-api-python-client', 'discord': 'discord.py', 'pyrogram': 'pyrogram tgcrypto', 'telethon': 'telethon', 'flask_cors': 'flask-cors', 'socks': 'pysocks', 'lxml': 'lxml', 'firebase_admin': 'firebase-admin', 'yt_dlp': 'yt-dlp', 'speech_recognition': 'SpeechRecognition'}

def log(msg):
    print("[SANDBOX] " + msg, flush=True)

def missing_packages(script, folder):
    try:
        tree = ast.parse(Path(script).read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return []
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            mods.add(node.module.split(".")[0])
    local = {p.stem for p in folder.glob("*.py")} | {p.name for p in folder.iterdir() if p.is_dir()}
    out = []
    for m in sorted(mods):
        if m in sys.stdlib_module_names or m in local:
            continue
        try:
            found = importlib.util.find_spec(m) is not None
        except Exception:
            found = False
        if not found:
            out.extend(IMPORT_TO_PIP.get(m, m).split())
    return out

def pip(args):
    base = [sys.executable, "-m", "pip", "install", "--user", "--no-input", "--disable-pip-version-check"]
    subprocess.run(base + args, timeout=600)

def main():
    script = Path(sys.argv[1]).resolve()
    folder = Path("/app")
    if folder not in script.parents:
        log("script outside /app refused"); sys.exit(2)
    try:
        req = folder / "requirements.txt"
        if req.exists():
            log("Installing requirements.txt ..."); pip(["-r", str(req)])
        miss = missing_packages(script, folder)
        if miss:
            log("Installing missing packages: " + " ".join(miss)); pip(miss)
        importlib.invalidate_caches()
    except Exception as e:
        log("Dependency install problem: %s" % e)
    sys.argv = [str(script)]
    sys.path.insert(0, str(folder))
    runpy.run_path(str(script), run_name="__main__")

if __name__ == "__main__":
    main()
