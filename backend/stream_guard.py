"""Invalidate pending cloud responses on disconnect, session or source change."""


class StreamGuard:
    def __init__(self):
        self.epoch = self.started = self.completed = 0

    def reset(self, state):
        self.epoch += 1
        state.ecg_buffer.clear()
        state.prediction_history.clear()
        state.latest_diagnostic = state.latest_prediction = None
        state._eval_counter = 0

    def begin(self):
        self.started += 1
        return self.epoch, self.started

    def accept(self, ticket):
        epoch, seq = ticket
        if self.epoch != epoch or seq <= self.completed:
            return False
        self.completed = seq
        return True
