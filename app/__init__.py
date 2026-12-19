"""Contract check shop refund desk."""
from .desk import Desk


class App:
    def __init__(self, version, world, store, log=None, llm=None):
        self._desk = Desk(version, world, store, log, llm)

    def handle(self, delivery):
        return self._desk.handle(delivery)


__all__ = ["App"]
