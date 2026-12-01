"""Offline logic test with a FAKE aiogram (tests/stubs). Does not prove Telegram accepts the buttons - only the bot logic."""
import os, sys, asyncio, types as pytypes
import shutil, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp()
shutil.copytree(os.path.join(HERE, '..', 'bot'), os.path.join(TMP, 'bot'), ignore=shutil.ignore_patterns('__pycache__', 'inf', 'upload_bots', '.env'))
sys.path.insert(0, os.path.join(HERE, 'stubs')); sys.path.insert(0, os.path.join(TMP, 'bot'))  # fake aiogram: logic test only
os.environ.update(BOT_TOKEN='123:abc', OWNER_ID='1', ADMIN_ID='2', YOUR_USERNAME='@own', UPDATE_CHANNEL='https://t.me/mychan')
os.chdir(os.path.join(TMP, 'bot'))
import app, admin_ext as ax, store
from aiogram import types

sent = []
class FakeBot:
    id = 999
    async def send_message(self, chat_id, text, **k): sent.append((chat_id, text, k)); return pytypes.SimpleNamespace(message_id=1)
    async def send_photo(self, chat_id, photo, caption=None, **k): sent.append((chat_id, 'PHOTO:' + str(caption), k))
    async def get_chat_member(self, chat_id, user_id):
        return pytypes.SimpleNamespace(status=MEMBER.get((str(chat_id), user_id), 'left'))
    async def get_chat(self, x): return pytypes.SimpleNamespace(first_name='Late', last_name=None, username='late', id=int(x) if str(x).lstrip('-').isdigit() else -100, title='T', invite_link=None)
    async def me(self): return pytypes.SimpleNamespace(id=999)
MEMBER = {}
ax.C.bot = FakeBot()

class Msg(types.Message):
    def __init__(s, user, text='/start'):
        s.from_user = user; s.text = text; s.chat = pytypes.SimpleNamespace(id=user.id); s.answers = []
    async def answer(s, text, **k): s.answers.append((text, k)); return s
def U(i, f='Name', u=None): return pytypes.SimpleNamespace(id=i, first_name=f, last_name=None, username=u, is_bot=False, full_name=f)
class St:
    def __init__(s): s.v=None
    async def clear(s): s.v=None

gate = ax.GateMiddleware()
async def run(ev, user):
    called = []
    async def h(e, d): called.append(1); return 'H'
    r = await gate(h, ev, {'event_from_user': user, 'state': St()})
    await asyncio.sleep(0.05)
    return r, bool(called)

def check(name, cond):
    print(('PASS ' if cond else 'FAIL ') + name)
    if not cond: check.bad += 1
check.bad = 0

async def main():
    # --- keyboards / colours
    kb_user = app.get_reply_keyboard(500); kb_admin = app.get_reply_keyboard(1)
    flat = lambda kb: [b for r in kb.keyboard for b in r]
    check('normal user has NO admin button', all('Admin' not in b.text for b in flat(kb_user)))
    check('admin sees admin button', any('Admin' in b.text for b in flat(kb_admin)))
    st = {b.text: getattr(b, 'style', None) for b in flat(kb_admin)}
    check('colours: Upload green / Files blue / Help none', st['📤 Upload']=='success' and st['📁 My Files']=='primary' and st['🆘 Help'] is None)
    ak = ax.admin_menu_kb(1); texts = {b.text: getattr(b,'style',None) for b in flat(ak)}
    check('admin menu: lock red', texts['🔒 Lock Bot']=='danger')
    check('sub-admin w/o perms sees only Back', [b.text for b in flat(ax.admin_menu_kb(77))]==['⬅️ Back'])

    # --- new user: saved + admins notified (even when blocked by force-join)
    sent.clear(); MEMBER.clear()
    m = Msg(U(100, 'Ravi', 'ravi'))
    r, called = await run(m, m.from_user)
    check('force-join blocks non-member', not called and any(('ACCESS' in t or 'join' in t.lower()) for c, t, k in sent if c == 100))
    notif = [t for c, t, _ in sent if c in (1, 2) and 'New user' in t]
    check('admin got NEW USER msg with id/name/username', notif and '100' in notif[0] and 'Ravi' in notif[0] and '@ravi' in notif[0])
    sent.clear(); r, called = await run(Msg(U(100,'Ravi','ravi')), U(100,'Ravi','ravi'))
    check('no duplicate new-user notice', not [1 for c,t,_ in sent if 'New user' in t])
    join_msgs = [k for c,t,k in sent if c==100]
    btns = [b for row in join_msgs[0]['reply_markup'].inline_keyboard for b in row]
    check('join button green(url) + verify blue', btns[0].style=='success' and btns[1].style=='primary' and btns[1].callback_data=='check_join')

    # --- member passes
    MEMBER[('@mychan',100)] = 'member'; ax._member_cache.clear()
    r, called = await run(Msg(U(100,'Ravi','ravi')), U(100,'Ravi','ravi'))
    check('member passes gate', called)

    # --- force-join OFF
    store.set_flag('fs_enabled', False); MEMBER.clear(); ax._member_cache.clear()
    r, called = await run(Msg(U(101)), U(101)); check('force-join OFF lets users in', called)
    store.set_flag('fs_enabled', True)

    # --- lock
    m = Msg(U(1,'Owner'), ax.BTN_LOCK); await ax.lock_toggle(m)
    check('lock toggled on', store.is_locked() and 'LOCKED' in m.answers[-1][0])
    sent.clear(); mm = Msg(U(102)); r, called = await run(mm, U(102))
    check('locked: user gets English locked msg, handler not run', not called and 'currently locked' in mm.answers[0][0])
    r, called = await run(Msg(U(1)), U(1)); check('locked: admin still passes', called)
    m = Msg(U(1,'Owner'), ax.BTN_UNLOCK); await ax.lock_toggle(m)
    check('unlock works (2nd click)', not store.is_locked())
    check('lock keyboard label flips', any(b.text==ax.BTN_UNLOCK for b in flat(ax.admin_menu_kb(1))) is False)

    # --- ban / unban
    MEMBER[('@mychan',103)]='member'
    await ax.do_ban(103, 1)
    mm = Msg(U(103)); r, called = await run(mm, U(103)); check('banned user blocked', not called and 'banned' in mm.answers[0][0].lower())
    check('cannot ban admin', await ax.do_ban(2, 1) is not None)
    await ax.do_unban(103, 1); r, called = await run(Msg(U(103)), U(103)); check('unbanned user passes', called)

    # --- premium grant: DM with full details + per-user limits
    sent.clear()
    exp, ok = await ax.grant_premium(100, 30, 50, 200, None, '1 Month', 1)
    dm = [t for c,t,_ in sent if c==100][-1]
    check('premium DM has plan/days/expiry/limits', all(x in dm for x in ('Premium activated','1 Month','30 days','Max files: <b>50','200 MB')))
    check('per-user limits applied', app.get_user_file_limit(100)==50 and app.get_user_upload_limit_mb(100)==200 and app.get_user_running_limit(100)==app.quota_value('premium_running'))
    await ax.revoke_premium(100, 1); check('revoked -> free limits', app.get_user_file_limit(100)==app.quota_value('free_files'))

    # --- premium request from user -> admin message
    sent.clear(); ax._req_cooldown.clear()
    class CB(types.CallbackQuery):
        def __init__(s,user,data): s.from_user=user; s.data=data; s.message=Msg(user); s.alerts=[]
        async def answer(s,t=None,**k): s.alerts.append(t)
    cb = CB(U(100,'Ravi','ravi'),'buy:1'); await ax.cb_buy(cb)
    adm = [t for c,t,k in sent if c in (1,2) and 'Premium request' in t]
    check('admin gets premium request (id/name/plan)', adm and '100' in adm[0] and 'Ravi' in adm[0] and '3 Months' in adm[0])
    check('user told admin will contact', 'contact you shortly' in cb.message.answers[-1][0])

    # --- users list never fakes data
    t, kb = await ax.render_users(0)
    check('users list renders', 'Total' in t or 'total' in t)
    # --- permissions
    check('owner has admins perm; env admin does not', ax.has_perm(1,'admins') and not ax.has_perm(2,'admins') and ax.has_perm(2,'ban'))
    app.admin_ids.add(55); store.set_perms(55,['users'])
    check('sub-admin only granted feature', ax.has_perm(55,'users') and not ax.has_perm(55,'ban') and not ax.has_perm(55,'admins'))
    # upload screen no longer crashes
    cbx = CB(U(100), 'upload_file'); await app.callback_upload_file(cbx) if False else None
    class CB2(CB):
        pass
    c2 = CB2(U(100,'Ravi'),'upload_file'); 
    async def et(text, **k): c2.shown = text
    c2.message = pytypes.SimpleNamespace(edit_text=et)
    await app.callback_upload_file(c2); check('upload_file callback runs (old NameError fixed)', 'UPLOAD FILES' in c2.shown)
    print('\nFAILED:', check.bad)
asyncio.run(main())
