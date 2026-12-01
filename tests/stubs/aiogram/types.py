
class _Base:
    def __init__(self,*a,**k):
        self.__dict__.update(k)
class User(_Base): pass
class Message(_Base): pass
class CallbackQuery(_Base): pass
class InlineKeyboardMarkup(_Base): pass
class ReplyKeyboardMarkup(_Base): pass
class InlineKeyboardButton(_Base): pass
class KeyboardButton(_Base): pass
class FSInputFile(_Base): pass
