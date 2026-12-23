"""Read-only, per-command budget. All deadlines use monotonic time."""
class ReadWindow:
    def __init__(self, started):
        self.started, self.count, self.last = started, 0, None

    def due(self, now, cooldown):
        if self.count >= 2:
            return None
        due = max(now, self.started + (5 if self.count == 0 else 15), cooldown,
                  self.last + 10 if self.last is not None else self.started)
        return due if due < self.started + 20 else None

    def read_at(self, now):
        self.count += 1
        self.last = now

