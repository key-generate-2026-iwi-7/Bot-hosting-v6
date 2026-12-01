
class FSMContext:
    def __init__(s): s.st=None; s.data={}
    async def set_state(s,v=None): s.st=v
    async def get_state(s): return s.st
    async def update_data(s,**k): s.data.update(k)
    async def get_data(s): return dict(s.data)
    async def clear(s): s.st=None; s.data={}
