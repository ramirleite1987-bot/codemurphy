"""A request that gets stuck is sent a second time, and none waits longer than its timeout."""
from dataclasses import replace
import json
import socket
import threading
import time
from unittest import TestCase
from unittest.mock import patch

from codemurphy import approval, patience
from codemurphy.config import load_config
from codemurphy.patience import Patient
from codemurphy.providers import TIMEOUT_ERROR, ModelError, Reply, call
from codemurphy.render import markdown
from codemurphy.review import run_review
from codemurphy.telemetry import MODEL_EVENT, review_events
from test_review_stages import added, answer, config, finding

[MODEL] = load_config({"models": [{"id": "m", "model": "x", "api_key_env": None}]}).models
ANSWER = Reply("ok", 7, 3, "x-1", .5)


class Provider:
    """Plays one entry of `script` per request: a reply or an error, or a function that returns or raises one."""

    def __init__(self, *script):
        self.script, self.seconds, self.lock, self.free = list(script), [], threading.Lock(), threading.Event()

    def __call__(self, model, system, data, timeout, **options):
        with self.lock:
            step = self.script[len(self.seconds)]
            self.seconds.append(timeout)
        result = step(self) if callable(step) else step
        if isinstance(result, BaseException):
            raise result
        return result

    @staticmethod
    def stuck(self):
        self.free.wait(30)
        return ANSWER


class PatienceTestCase(TestCase):
    def setUp(self):
        # A second copy after a tenth of a second, and seconds left for a slow machine to get its answer. On such a machine
        # any request may get one, so a test that wants none asks for `never`.
        for name, value in (("REPEAT_FROM", 5), ("REPEAT_AFTER", .02)):
            patcher = patch.object(patience, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def never():
        return patch.object(patience, "REPEAT_AFTER", 1)

    def until(self, ready):
        end = time.monotonic() + 20
        while not ready():
            self.assertLess(time.monotonic(), end, "took too long")
            time.sleep(.005)

    def provider(self, *script):
        provider = Provider(*script)
        self.addCleanup(provider.free.set)
        return provider


class PatientTests(PatienceTestCase):
    def ask(self, provider, *, parallel=4, timeout=5):
        patient = Patient(provider, parallel)
        return patient(MODEL, "s", "{}", timeout), patient

    def test_a_stuck_request_is_sent_again_and_the_first_answer_counts(self):
        provider = self.provider(Provider.stuck, ANSWER)
        reply, patient = self.ask(provider)
        # What the abandoned copy used is unknown: the total must not look complete.
        self.assertEqual(reply, Reply("ok", None, None, "x-1", None))
        self.assertEqual(patient.repeated, {"m": 1})
        self.assertEqual((len(provider.seconds), provider.seconds[0], 1 <= provider.seconds[1] < 5), (2, 5, True))

    def test_the_first_copy_still_counts_when_it_answers_first(self):
        first = self.provider(lambda self: self.free.wait(30) and Reply("late", 1, 1), None)
        first.script[1] = lambda self: (self.free.set(), time.sleep(30))
        self.assertEqual(self.ask(first)[0].content, "late")

    def test_an_answer_in_time_is_left_as_it_is(self):
        provider = self.provider(ANSWER)
        with patch.object(patience, "REPEAT_AFTER", .8):
            reply, patient = self.ask(provider)
        self.assertIs(reply, ANSWER)
        self.assertEqual((provider.seconds, patient.repeated), ([5], {}))

    def test_a_short_timeout_repeats_nothing(self):
        provider = self.provider(Provider.stuck)
        with self.assertRaisesRegex(ModelError, TIMEOUT_ERROR) as caught:
            self.ask(provider, timeout=.2)
        self.assertTrue(caught.exception.too_much)
        self.assertEqual(len(provider.seconds), 1)

    def test_one_request_at_a_time_repeats_nothing(self):
        provider = self.provider(lambda self: (time.sleep(.4), ANSWER)[1])
        self.assertIs(self.ask(provider, parallel=1)[0], ANSWER)
        self.assertEqual(len(provider.seconds), 1)

    def test_a_failure_before_that_is_raised_at_once(self):
        failure = ModelError("HTTP 503", retryable=True, status=503)
        provider = self.provider(failure)
        with self.assertRaises(ModelError) as caught:
            self.ask(provider)
        self.assertIs(caught.exception, failure)
        self.assertEqual(len(provider.seconds), 1)

    def test_one_copy_that_fails_does_not_fail_the_request(self):
        def fail(self):
            self.free.wait(30)
            return ModelError("HTTP 500")

        def answer_later(self):
            self.free.set()
            time.sleep(.1)
            return ANSWER
        self.assertEqual(self.ask(self.provider(fail, answer_later))[0].content, "ok")

        def refused(self):
            self.free.set()
            return ModelError("HTTP 429", status=429)
        self.assertEqual(self.ask(self.provider(lambda self: (self.free.wait(30), time.sleep(.1), ANSWER)[2], refused))[0].content, "ok")
        with self.assertRaisesRegex(ModelError, "HTTP 500"):
            self.ask(self.provider(fail, refused))

    def test_the_second_copy_waits_for_room(self):
        others = [threading.Event() for _ in range(2)]
        order, replies = [], []

        def provider(model, system, data, timeout, **options):
            order.append(data)
            if data == "stuck" and order.count("stuck") == 1:
                others[0].wait(30), others[1].wait(30)
            elif data != "stuck":
                others[int(data)].wait(30)
            return replace(ANSWER, content=data)
        patient = Patient(provider, 3)

        def start(name):
            threading.Thread(target=lambda: replies.append(patient(MODEL, "s", name, 20).content), daemon=True).start()
        with self.never():
            start("0"), start("1")
            self.until(lambda: len(order) == 2)
        start("stuck")
        self.until(lambda: len(order) == 3)
        time.sleep(.6)  # Its second copy is due after .4, and three requests are running.
        self.assertEqual((sorted(order), patient.repeated), (["0", "1", "stuck"], {}))
        others[0].set()
        self.until(lambda: len(replies) == 2)
        self.assertEqual((sorted(replies), order[-1], patient.repeated), (["0", "stuck"], "stuck", {"m": 1}))
        others[1].set()
        self.until(lambda: len(replies) == 3)

    def test_a_server_that_only_sends_blanks_is_cut_at_the_timeout(self):
        with socket.create_server(("127.0.0.1", 0)) as server:
            def serve():
                with server.accept()[0] as client:
                    client.recv(65536)
                    client.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n")
                    try:
                        for _ in range(200):
                            client.sendall(b" ")
                            time.sleep(.05)
                    except OSError:
                        pass
            threading.Thread(target=serve, daemon=True).start()
            model = replace(MODEL, base_url=f"http://127.0.0.1:{server.getsockname()[1]}")
            started = time.monotonic()
            with self.assertRaisesRegex(ModelError, TIMEOUT_ERROR):
                Patient(call, 1)(model, "s", "{}", .3)
            self.assertLess(time.monotonic() - started, 5)


class StuckReviewTests(PatienceTestCase):
    files = [added(f"f{number}.ts", "const a = 1;" + " " * 500) for number in range(3)]

    def test_a_review_with_a_stuck_batch_ends_with_its_verdict(self):
        asked, free = [], threading.Event()
        self.addCleanup(free.set)

        def provider(model, system, data, timeout):
            data = json.loads(data)
            key = (model.id, data.get("input", data)["diff"][0][0])
            asked.append(key)
            if key in (("main", "f1.ts"), ("check", "f0.ts")) and asked.count(key) == 1:
                free.wait(30)
            if model.id == "check":
                return answer(confirmed=[{"id": x["id"], "quote": x["evidence"]} for x in data["candidates"]])
            return answer(findings=[finding(key[1])])
        report = run_review(replace(config(chunk_chars=700), timeout=5), self.files, provider=provider, formal=True)
        main, check = report["models"]["main"], report["verification"]
        self.assertEqual((main["requests"], main["failed_requests"], main["input_tokens"]), (3, 0, None))
        self.assertEqual((check["requests"], check["failed_requests"], len(report["findings"])), (3, 0, 3))
        # At least the stuck one of each model, and on a slow machine maybe others.
        repeated = [main["repeated_requests"], check["repeated_requests"]]
        self.assertEqual((min(repeated) >= 1, len(asked)), (True, 6 + sum(repeated)))
        text = markdown(report)
        self.assertIn(f"main: {repeated[0]} request(s) got stuck and were sent again", text)
        self.assertIn(f"{repeated[1]} request(s) got stuck and were sent again.", text)
        events = [x["properties"] for x in review_events(report, command="review", exit_code=0, duration_ms=1, environ={})
                  if x["event"] == MODEL_EVENT]
        self.assertEqual([x["repeated_requests"] for x in events], repeated)

    def test_nothing_is_said_when_nothing_was_repeated(self):
        with patch.object(patience, "REPEAT_AFTER", .8):
            report = run_review(replace(config(two=False), timeout=5), self.files, provider=lambda *_: answer(findings=[]))
        self.assertNotIn("repeated_requests", report["models"]["main"])
        self.assertNotIn("sent again", markdown(report))

    def test_the_check_of_earlier_threads_is_not_lost_to_a_stuck_request_either(self):
        provider = self.provider(Provider.stuck, answer(threads=[{"id": "T1", "addressed": True, "reason": "Fixed."}]))
        comment = {"author": {"login": "codemurphy[bot]"}, "body": "Finding"}
        row = {"state": "check", "path": "f0.ts", "line": 1, "thread": {"comments": {"nodes": [comment]}}}
        warnings = approval.judge([row], self.files, MODEL, replace(config(), timeout=5), provider)
        self.assertEqual((warnings, row["state"], len(provider.seconds)), ([], "answered", 2))
