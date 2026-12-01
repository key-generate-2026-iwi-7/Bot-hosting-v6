"""Root launcher for Render: `python app.py`.

Put this file in the repository ROOT (next to requirements.txt).
It finds the real bot (bot/app.py) and runs it.
"""
import os
import sys
import runpy
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SELF = Path(__file__).resolve()


def find_bot_app():
    # 1) normal layout: <root>/bot/app.py
    for p in (ROOT / "bot" / "app.py", ROOT / "b3_upgrade" / "bot" / "app.py"):
        if p.is_file() and p.resolve() != SELF:
            return p
    # 2) fallback: search sub-folders for an app.py that belongs to the bot
    for p in sorted(ROOT.rglob("app.py")):
        if p.resolve() == SELF or any(x in p.parts for x in ("tests", "stubs", ".git", "venv", ".venv")):
            continue
        if (p.parent / "admin_ext.py").is_file() and (p.parent / "store.py").is_file():
            return p
    return None


bot_app = find_bot_app()
if bot_app is None:
    print("ERROR: bot/app.py not found. Upload the 'bot' folder to the repository root.", flush=True)
    sys.exit(1)

bot_dir = bot_app.parent
os.chdir(bot_dir)
sys.path.insert(0, str(bot_dir))
runpy.run_path(str(bot_app), run_name="__main__")
