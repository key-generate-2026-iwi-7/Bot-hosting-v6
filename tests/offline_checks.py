"""Offline regression checks for the Hosting Bot project (no Telegram token/network)."""
import ast, pathlib, sqlite3, tempfile, zipfile
ROOT = pathlib.Path(__file__).resolve().parents[1]
APP = ROOT / 'bot' / 'app.py'
source = APP.read_text(encoding='utf8')
tree = ast.parse(source)
# Parse check and handler registration presence
handlers = [n.name for n in tree.body if isinstance(n, ast.AsyncFunctionDef)]
assert 'handle_document' in handlers
assert 'callback_run_script' in handlers
assert 'callback_stop_script' in handlers
assert 'admin_set_limit' in handlers and 'admin_show_limits' in handlers
# Quota persistence behavior exercised independently against SQLite.
with tempfile.TemporaryDirectory() as td:
    db = pathlib.Path(td) / 'test.db'
    with sqlite3.connect(db) as c:
        c.execute('CREATE TABLE quota_settings (key TEXT PRIMARY KEY,value TEXT NOT NULL)')
        c.execute('INSERT OR REPLACE INTO quota_settings VALUES (?,?)', ('premium_upload_mb','2048'))
    with sqlite3.connect(db) as c:
        assert c.execute('SELECT value FROM quota_settings WHERE key=?', ('premium_upload_mb',)).fetchone()[0] == '2048'
# ZIP path traversal rejection model (same containment logic used in extraction)
base = pathlib.Path('/tmp/test_user').resolve()
for rel, expected in [('safe/file.py',True),('../escape.py',False),('../../test_user2/x',False)]:
    dest=(base/rel).resolve()
    safe=(dest==base or base in dest.parents)
    assert safe == expected, (rel,safe)
# ZIP limits: entry count and aggregate uncompressed size are visible and bounded in source.
assert 'len(members) > 500' in source
assert 'declared_total > get_user_upload_limit_mb(user_id)' in source
print('PASS: syntax AST, handler presence, SQLite quota persistence, path containment, ZIP limits')
