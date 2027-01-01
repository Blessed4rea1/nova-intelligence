"""Groq is used only on purpose, never past its daily limit, and never leaks its key."""
import contextlib
import io
import json
import os
import sqlite3
import tempfile
import threading
import traceback
import unittest
from unittest import mock

from nova_intelligence import quality, records
from nova_intelligence.orchestration import ContextAuthority, Task, TaskLog
from nova_intelligence.providers import (DailyLimit, GroqProvider, OllamaProvider,
                                         ProviderAuthenticationError,
                                         ProviderConfigurationError, ProviderConnectionError,
                                         ProviderLimitReached, ProviderProtocolError,
                                         ProviderRateLimitError, ProviderRouter,
                                         ProviderTimeoutError)
from nova_intelligence.runtime import NovaRuntime

KEY = "gsk" + "_" + "s3cr" * 13
ASK = [{"role": "user", "content": "Hi"}]
POST = "nova_intelligence.providers.groq.post_json"


def reply(text="Hello", tokens=50, **choice):
    result = {"choices": [{"message": {"role": "assistant", "content": text}, **choice}]}
    return result if tokens is None else {**result, "usage": {"total_tokens": tokens}}


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "nova_usage.db")
        self.day = "2026-12-27"
        self.limit = self.limited()
        self.use(mock.patch.dict(os.environ, {"GROQ_API_KEY": KEY}))
        self.post = self.use(mock.patch(POST, return_value=reply()))

    def use(self, patch):
        self.addCleanup(patch.stop)
        return patch.start()

    def limited(self, requests=10, tokens=100_000, name="groq"):
        return DailyLimit(self.path, name, requests, tokens, today=lambda: self.day)


class TestDailyLimit(Base):
    def test_a_reservation_is_replaced_by_the_real_figure(self):
        day = self.limit.reserve(5000)
        self.assertEqual(self.limit.used(), (1, 5000))
        self.limit.correct(day, 5000, 70)
        self.assertEqual(self.limit.used(), (1, 70))

    def test_it_survives_a_restart_and_starts_again_each_day(self):
        self.limited(requests=1).reserve(10)
        with self.assertRaises(ProviderLimitReached):
            self.limited(requests=1).reserve(10)
        self.day = "2026-12-28"
        self.limited(requests=1).reserve(10)

    def test_an_answer_after_midnight_corrects_the_day_it_was_counted_on(self):
        day = self.limit.reserve(500)
        self.day = "2026-12-28"
        self.limit.correct(day, 500, 20)
        self.assertEqual((self.limit.used(), self.limit.used(day)), ((0, 0), (1, 20)))

    def test_the_limit_can_be_met_but_not_passed(self):
        self.limited(tokens=100).reserve(100)
        with self.assertRaises(ProviderLimitReached):
            self.limited(tokens=100).reserve(1)
        self.assertEqual(self.limit.used(), (1, 100))

    def test_providers_are_counted_apart(self):
        self.limit.reserve(10)
        self.assertEqual(self.limited(name="other").used(), (0, 0))

    def test_many_at_once_cannot_pass_it(self):
        passed = []

        def go():
            with contextlib.suppress(ProviderLimitReached):
                self.limited(requests=5).reserve(1)
                passed.append(1)

        threads = [threading.Thread(target=go) for _ in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual((len(passed), self.limit.used()[0]), (5, 5))

    def test_bad_settings_are_refused(self):
        for args in (("", 1, 1), ("x", -1, 1), ("x", True, 1), ("x", 1, 1.5), ("x", 1, None)):
            with self.subTest(args), self.assertRaises(ProviderConfigurationError):
                DailyLimit(self.path, *args)
        with self.assertRaises(ProviderConfigurationError):
            DailyLimit(":memory:", "x", 1, 1)


class TestGroq(Base):
    def groq(self, **settings):
        return GroqProvider(settings.pop("limit", self.limit), **settings)

    def test_it_sends_to_groq_only_and_counts_what_was_used(self):
        self.assertEqual(self.groq(temperature=0).chat(ASK), "Hello")
        url, body, headers, _timeout = self.post.call_args.args
        self.assertEqual(url, "https://api.groq.com/openai/v1/chat/completions")
        self.assertEqual(headers, {"Authorization": "Bearer " + KEY})
        self.assertEqual((body["model"], body["temperature"], body["max_completion_tokens"]),
                         ("openai/gpt-oss-120b", 0, 4096))
        self.assertEqual(self.limit.used(), (1, 50))

    def test_nothing_is_sent_at_the_limit(self):
        for limit in (self.limited(requests=0), self.limited(tokens=4000)):
            with self.assertRaises(ProviderLimitReached):
                self.groq(limit=limit).chat(ASK)
        self.post.assert_not_called()

    def test_nothing_is_sent_if_use_cannot_be_recorded(self):
        with open(self.path, "w") as file:
            file.write("this is not a database, it is only text" * 50)
        with self.assertRaises(ProviderLimitReached):
            self.groq().chat(ASK)
        self.post.assert_not_called()

    def test_unknown_use_counts_as_the_most_possible(self):
        most = 4096 + 256 + 2
        for n, odd in enumerate((None, "50", True, -5, 0), 1):
            self.post.return_value = reply(tokens=odd)
            self.groq().chat(ASK)
            self.assertEqual(self.limit.used(), (n, n * most))

    def test_failures_are_counted_by_what_they_may_have_used(self):
        for error, counted in ((ProviderConnectionError, (0, 0)),
                               (ProviderRateLimitError, (1, 0)),
                               (ProviderAuthenticationError, (2, 0)),
                               (ProviderTimeoutError, (3, 4354))):
            self.post.side_effect = error("x")
            with self.subTest(error.__name__), self.assertRaises(error):
                self.groq().chat(ASK)
            self.assertEqual(self.limit.used(), counted)

    def test_an_answer_survives_a_failed_correction(self):
        with mock.patch.object(DailyLimit, "_write", side_effect=[None, sqlite3.Error]):
            self.assertEqual(self.groq().chat(ASK), "Hello")

    def test_a_cut_off_or_empty_answer_is_refused(self):
        for bad in (reply(finish_reason="length"), reply(""), {}, {"choices": [1]}):
            self.post.return_value = bad
            with self.assertRaises(ProviderProtocolError):
                self.groq().chat(ASK)

    def test_no_key_means_no_request(self):
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": " "}):
            with self.assertRaises(ProviderConfigurationError):
                self.groq().chat(ASK)
        self.assertEqual(self.limit.used(), (0, 0))
        self.post.assert_not_called()

    def test_a_damaged_key_is_refused_without_showing_it(self):
        for odd in (KEY + "\u2026", KEY[:9] + "\n" + KEY[9:], KEY[:9] + " " + KEY[9:]):
            with mock.patch.dict(os.environ, {"GROQ_API_KEY": odd}):
                with self.assertRaises(ProviderConfigurationError) as caught:
                    self.groq().chat(ASK)
            self.assertNotIn(KEY[:9], str(caught.exception))
        self.assertEqual(self.limit.used(), (0, 0))
        self.post.assert_not_called()

    def test_the_key_is_in_no_error(self):
        for status in (400, 401, 429, 500):
            mock.patch.stopall()
            error = __import__("urllib.error").error.HTTPError(
                "https://api.groq.com", status, KEY, {}, io.BytesIO(KEY.encode()))
            with mock.patch.dict(os.environ, {"GROQ_API_KEY": KEY}), mock.patch(
                    "urllib.request.OpenerDirector.open", side_effect=error):
                try:
                    self.groq().chat(ASK)
                    self.fail("no error")
                except ProviderConfigurationError:
                    raise
                except Exception as exc:
                    self.assertNotIn(KEY, "".join(traceback.format_exception(
                        type(exc), exc, exc.__traceback__)))

    def test_bad_settings_are_refused(self):
        for bad in ({"limit": None}, {"model": " "}, {"api_key_env": "A-B"}, {"timeout": 0},
                    {"timeout": float("nan")}, {"timeout": 301}, {"temperature": 3},
                    {"max_answer_tokens": 0}):
            with self.subTest(bad), self.assertRaises(ProviderConfigurationError):
                self.groq(**bad)


class TestInNova(Base):
    def setUp(self):
        super().setUp()
        self.local = self.use(mock.patch.object(OllamaProvider, "chat", return_value="local"))
        self.log = TaskLog(":memory:")
        self.addCleanup(self.log.close)
        self.authority = ContextAuthority({"cloud": ["agent:writer", "llm:cloud"],
                                           "home": ["agent:writer"]})

    def ask(self, principal="cloud", limit=None, **task_input):
        runtime = NovaRuntime(ProviderRouter({"ollama": OllamaProvider(),
                                              "groq": GroqProvider(limit or self.limit)}),
                              authority=self.authority, task_log=self.log)
        return runtime.execute(Task("t", "writer", {"request": "Hi", **task_input}, {}),
                               self.authority.issue(principal))

    def test_only_when_named_and_allowed(self):
        self.assertEqual(self.ask().output["provider"], "ollama")
        self.assertEqual(self.ask("home", provider="groq").error_code,
                         "PROVIDER_PERMISSION_DENIED")
        self.post.assert_not_called()
        self.assertEqual(self.ask(provider="groq").output["response"], "Hello")

    def test_at_the_limit_it_stops_and_does_not_switch(self):
        result = self.ask(provider="groq", limit=self.limited(requests=0))
        self.assertEqual(result.error_code, "PROVIDER_LIMIT_REACHED")
        self.assertIn("limit of 0 groq requests", result.error_message)
        self.post.assert_not_called()
        self.local.assert_not_called()

    def test_the_log_says_where_each_request_was_meant_to_go(self):
        self.ask()
        self.ask(provider="groq")
        self.ask(provider="groq", limit=self.limited(requests=0))
        self.ask(provider="nobody " + KEY)
        entries = [json.loads(r["payload"]) for r in self.log._store.q(
            "SELECT payload FROM audit ORDER BY id")]
        self.assertEqual(
            [(e.get("provider"), e.get("cloud")) for e in entries if "agent" in e],
            [("ollama", False), ("groq", True), ("groq", True), (None, None)])
        self.assertEqual([e["error_code"] for e in entries if "agent" not in e],
                         [None, None, "PROVIDER_LIMIT_REACHED", "PROVIDER_CONFIGURATION_ERROR"])
        self.assertNotIn(KEY, str(entries))

    def test_it_is_in_the_log_before_anything_is_sent(self):
        def look(*_args):
            row, = self.log._store.q("SELECT payload FROM audit")
            self.assertIs(json.loads(row["payload"])["cloud"], True)
            return reply("Hello")
        self.post.side_effect = look
        self.assertTrue(self.ask(provider="groq").success)

    def test_each_step_of_a_workflow_says_it_too(self):
        self.authority = ContextAuthority({"cloud": ["agent:coder", "agent:reviewer",
                                                     "llm:cloud"]})
        self.post.return_value = reply("```python\nx = 1\n```")
        NovaRuntime(ProviderRouter({"ollama": OllamaProvider(), "groq": GroqProvider(self.limit)}),
                    authority=self.authority, task_log=self.log).execute(
            Task("t", "reviewed-code", {"request": "Set x", "provider": "groq"}, {}),
            self.authority.issue("cloud"))
        steps = [json.loads(r["payload"]) for r in self.log._store.q(
            "SELECT payload FROM audit WHERE action='task_started' ORDER BY id")]
        self.assertGreater(len(steps), 1)
        self.assertEqual({(s["agent"], s.get("provider")) for s in steps if "step" in s}
                         - {("coder", "groq"), ("reviewer", "groq")}, set())
        self.assertNotIn("provider", steps[0])  # the workflow itself sends nothing

    def test_a_provider_with_an_odd_name(self):
        name = "my secret " + KEY
        router = ProviderRouter({name: OllamaProvider()}, name)
        NovaRuntime(router, authority=self.authority, task_log=self.log).execute(
            Task("t", "writer", {"request": "Hi"}, {}), self.authority.issue("home"))
        row = self.log._store.q("SELECT payload FROM audit ORDER BY id")[0]
        self.assertRegex(json.loads(row["payload"])["provider"], "^sha256:")

    def test_a_groq_key_is_not_sent(self):
        self.assertEqual(self.ask(provider="groq", request="Is " + KEY + " valid?").error_code,
                         "GUARDIAN_SECRET_TO_CLOUD")
        self.post.assert_not_called()


class TestMeasuring(Base):
    def run_quality(self, *args):
        out = io.StringIO()
        old = os.getcwd()
        os.chdir(os.path.dirname(self.path))
        try:
            with mock.patch.object(quality.time, "sleep") as self.sleep, \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                return quality.main(["--provider", "groq", *args]), out.getvalue()
        finally:
            os.chdir(old)

    def test_the_planner_on_groq(self):
        self.post.return_value = reply("1. writer: correct the spelling")
        code, out = self.run_quality("--agent", "planner")
        self.assertEqual((code, self.post.call_count, self.sleep.call_count), (0, 6, 5))
        self.assertIn("model openai/gpt-oss-120b", out)
        self.assertRegex(out, r"planner +form +3 of 6 ")
        checks, did = records.verify(os.path.dirname(self.path))
        self.assertTrue(all(ok for _, ok, _ in checks), checks)
        self.assertEqual([(r["name"], r["cloud"], r["result"]) for r in did],
                         [("planner", "groq", "done")] * 6)

    def test_nothing_is_sent_if_it_can_not_be_recorded(self):
        with TaskLog(os.path.join(os.path.dirname(self.path), "nova_tasks.db")):
            code, out = self.run_quality("--agent", "planner")
        self.assertEqual(code, 2)
        self.assertIn("already open in another NOVA process", out)
        self.post.assert_not_called()

    def test_measuring_a_local_model_keeps_no_log(self):
        with mock.patch.object(OllamaProvider, "chat", return_value="1. writer: do it"):
            self.assertEqual(self.run_quality("--agent", "planner", "--provider", "ollama")[0], 0)
        self.assertEqual(os.listdir(os.path.dirname(self.path)), [])

    def test_no_question_looks_like_a_secret(self):
        with mock.patch.object(quality, "GROQ_REQUESTS", 1000):
            code, out = self.run_quality()  # each passes Guardian, so each is asked
        asked = [q for q in quality.QUESTIONS if q.agent != "memory-keeper"]
        self.assertEqual((code, self.post.call_count), (0, len(asked)), out)

    def test_more_than_a_day_allows_is_refused_before_it_begins(self):
        with self.assertRaises(SystemExit):
            self.run_quality()
        self.post.assert_not_called()

    def test_the_memory_agent_stays_local(self):
        with self.assertRaises(SystemExit):
            self.run_quality("--agent", "memory-keeper")
        self.post.assert_not_called()

    def test_it_says_why_it_stopped(self):
        self.post.side_effect = ProviderAuthenticationError("Provider rejected the credentials")
        code, out = self.run_quality("--agent", "planner")
        self.assertEqual(code, 2)
        self.assertIn("(Provider rejected the credentials)", out)

    def test_a_missing_key_is_asked_for_and_never_shown(self):
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": ""}), \
                mock.patch.object(quality.getpass, "getpass", return_value=KEY) as asked:
            _code, out = self.run_quality("--agent", "planner")
        asked.assert_called_once()
        self.assertEqual(self.post.call_args.args[2], {"Authorization": "Bearer " + KEY})
        self.assertNotIn(KEY, out)


if __name__ == "__main__":
    unittest.main()
