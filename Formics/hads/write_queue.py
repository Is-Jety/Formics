"""FIFO admission for worker threads sharing a store. SQLite still arbitrates across processes."""
from collections import deque
from contextlib import contextmanager
from threading import Condition,get_ident


class WriteQueue:
    def __init__(self):
        self.turn=Condition()
        self.waiting=deque()

    @contextmanager
    def enter(self):
        ident=get_ident()
        with self.turn:
            if ident in self.waiting:
                raise RuntimeError('Nested ledger transaction')
            self.waiting.append(ident)
            try:
                self.turn.wait_for(lambda:self.waiting[0]==ident)
            except BaseException:
                self.waiting.remove(ident)
                self.turn.notify_all()
                raise
        try:
            yield
        finally:
            with self.turn:
                self.waiting.popleft()
                self.turn.notify_all()
