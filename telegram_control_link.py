"""AR4d.4b: serial control-link health, not an execution grant.

Only the serial Host owner mutates this state. The poller samples the clock
when a response arrives; that timestamp is admitted only after processing
the page. This is a checkpoint policy, not a real-time watchdog.
"""
import time


def _valid_time(value):
    return type(value) in (int, float) and 0 <= value < float("inf")


class ControlLink:
    def __init__(self, max_silence_seconds, *, clock=time.monotonic):
        if type(max_silence_seconds) is not int or not 60 <= max_silence_seconds <= 600:
            raise ValueError("Control link silence must be 60..600 seconds")
        self.max_silence_seconds = max_silence_seconds
        self.clock = clock
        self.last_observed = None
        self.recovery_required = True

    def current(self):
        now = self.clock()
        last = self.last_observed
        if (last is None or not _valid_time(now) or not _valid_time(last)
                or now < last or now - last >= self.max_silence_seconds):
            self.recovery_required = True
        return not self.recovery_required

    def observe(self, updates, observed_at):
        """Accept only a recent processed page; recovery needs an empty page.

        An empty response is observed link health, not independent evidence
        of owner presence or proof of all possible Telegram delivery.
        """
        now = self.clock()
        if (type(updates) is not list or not _valid_time(now)
                or not _valid_time(observed_at) or observed_at > now
                or now - observed_at >= self.max_silence_seconds):
            return False
        if self.recovery_required and updates:
            return False
        if (not self.recovery_required and self.last_observed is not None
                and observed_at < self.last_observed):
            return False
        self.last_observed = observed_at
        self.recovery_required = False
        return True
