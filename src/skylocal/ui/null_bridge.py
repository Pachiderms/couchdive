"""Remplaçant de l'overlay quand il est désactivé (n'importe pas Qt)."""


class _Sig:
    def emit(self, *args) -> None:
        pass


class NullBridge:
    show_target = _Sig()
    set_status = _Sig()
    clear = _Sig()
