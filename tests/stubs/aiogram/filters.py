class Command:
    def __init__(s,*a,**k): pass
    def __and__(s,o): return s
class StateFilter(Command): pass
