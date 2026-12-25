"""Ask again when a request gets stuck, instead of spending all its time waiting and losing the review with it.

A busy provider sometimes takes a request and never answers it, while the same one sent again gets its answer in seconds.
"""
from collections import Counter
from dataclasses import replace
import threading
import time

from .providers import TIMEOUT_ERROR, ModelError

# A request allowed to take this many seconds is sent again after this share of them. A shorter one fails soon enough.
REPEAT_FROM = 120
REPEAT_AFTER = .5


class Patient:
    """A provider that waits no longer than the timeout and sends a stuck request a second time, and only once.

    The first answer counts. The second copy only goes out while fewer than `parallel` requests are running, so it never
    delays another batch, and a limit of one request at a time repeats none.
    """

    def __init__(self, provider, parallel):
        self.provider, self.parallel = provider, parallel
        # How many requests of each model needed a second copy.
        self.repeated = Counter()
        self._running = 0
        self._changed = threading.Condition()

    def __call__(self, model, system, data, timeout, **options):
        outcomes = {}

        def send(copy, seconds):
            try:
                outcome = self.provider(model, system, data, seconds, **options), None
            except BaseException as exc:
                outcome = None, exc
            with self._changed:
                self._running -= 1
                outcomes[copy] = outcome
                self._changed.notify_all()

        def start(copy, seconds):
            # Nobody waits for the copy that loses, so its thread must not keep the process alive.
            threading.Thread(target=send, args=(copy, seconds), daemon=True).start()
            self._running += 1

        now = time.monotonic()
        end, again = now + timeout, now + timeout * REPEAT_AFTER
        copies, most = 1, 2 if timeout >= REPEAT_FROM else 1
        with self._changed:
            start(1, timeout)
            while True:
                if answers := [reply for reply, error in outcomes.values() if error is None]:
                    # What the other copy used is unknown, and so is the total.
                    return answers[0] if copies == 1 else replace(answers[0], input_tokens=None, output_tokens=None,
                                                                  billed_usd=None)
                if len(outcomes) == copies:
                    raise outcomes[1][1]
                now = time.monotonic()
                if now >= end:
                    # The socket has the same limit, but between two bytes: some gateways send blanks while they wait.
                    raise ModelError(TIMEOUT_ERROR, too_much=True)
                if copies < most and now >= again and self._running < self.parallel:
                    copies += 1
                    self.repeated[model.id] += 1
                    start(copies, max(1, int(end - now)))
                # Any request that ends wakes this one up: it may leave the room its second copy needs.
                self._changed.wait((again if copies < most and now < again else end) - now)
