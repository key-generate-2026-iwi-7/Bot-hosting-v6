
class _Flt:
    def __init__(self,*a,**k): pass
    def __and__(s,o): return s
    def __or__(s,o): return s
    def __invert__(s): return s
    def __eq__(s,o): return _Flt()
    __hash__=object.__hash__
    def __getattr__(s,n):
        if n.startswith('__'): raise AttributeError(n)
        return lambda *a,**k: _Flt()
class _F(_Flt):
    def __getattr__(s,n):
        if n.startswith('__'): raise AttributeError(n)
        return _Flt()
F=_F()
class BaseMiddleware: pass
class Bot:
    def __init__(self,token=None,**k): self.token=token
class _Obs:
    def __init__(s): s.handlers=[]; s.mw=[]
    def __call__(s,*f):
        def deco(fn): s.handlers.append((f,fn)); return fn
        return deco
    def outer_middleware(s,m): s.mw.append(m)
class Router:
    def __init__(s): s.message=_Obs(); s.callback_query=_Obs()
class Dispatcher(Router):
    def __init__(s,storage=None): super().__init__(); s.routers=[]
    def include_router(s,r): s.routers.append(r)
    async def start_polling(s,b): pass
from . import types
