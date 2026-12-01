"""Offline checks for the sandbox + B2 key design (no Docker/network needed)."""
import pathlib, sys
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bot"))
import sandbox, b2_storage
assert sandbox.valid_filename("bot.py") and not sandbox.valid_filename("../.env") and not sandbox.valid_filename("a/b.py")
cmd = sandbox.build_command(111, "bot.py", "/data/upload_bots/111", ".py")
j = " ".join(cmd)
assert "/data/upload_bots/111:/app" in j and ".env" not in j and "docker.sock" not in j
assert "--cap-drop ALL" in j and "--read-only" in j and "no-new-privileges" in j
assert j.count(" -v ") == 2            # user folder + read-only entrypoint only
assert not any(a.startswith("B2_") or a.startswith("BOT_TOKEN") for a in cmd)
assert sandbox.container_name(1, "a.py") != sandbox.container_name(2, "a.py")
k1, k2 = b2_storage.object_key(1, "bot.py"), b2_storage.object_key(2, "bot.py")
assert k1.startswith("users/1/files/") and k2.startswith("users/2/files/") and k1 != k2
assert b2_storage.object_key(1, "../../users/2/x.py").startswith("users/1/files/")
src = (ROOT / "bot" / "app.py").read_text(encoding="utf8")
assert 'startswith(("B2_", "R2_", "AWS_"))' in src
assert "sandbox.build_command" in src and "sandbox.available" in src
print("PASS: sandbox command, per-user isolation, B2 key scoping, B2/secret env stripped")
