"""Azure gets only what was approved, never past the limits, and its key never shows."""
import contextlib
import os
import sqlite3
import tempfile
import threading
import traceback
import unittest
from unittest import mock

from nova_intelligence.providers import (AzureProvider, ProviderAnswerCutOff,
                                         ProviderAuthenticationError, ProviderBudgetReached,
                                         ProviderConfigurationError, ProviderConnectionError,
                                         ProviderContentRefused, ProviderError,
                                         ProviderLimitReached, ProviderNotApproved,
                                         ProviderProtocolError, ProviderRateLimitError,
                                         ProviderTimeoutError, SpendLimit)
from nova_intelligence.providers.azure import (MESSAGE_TOKENS, OVERHEAD_TOKENS, Approvals,
                                                   Tokens)
from nova_intelligence.providers.usage import DOLLAR, Used
from tests.fake_azure import API_KEY, KEY, RESOURCE, URL, FakeAzure, answer, token

ASK = [{"role": "user", "content": "Hi"}]
IN, OUT = 150, 600  # billionths of a dollar for a token
MOST = (2 + OVERHEAD_TOKENS + MESSAGE_TOKENS) * IN + 4096 * OUT


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "nova_usage.db")
        self.day = "2027-01-15"

    def limited(self, month=DOLLAR, day=DOLLAR, requests=100, session=10 ** 6, name="azure"):
        return SpendLimit(self.path, name, IN, OUT, month, day, requests, session,
                          today=lambda: self.day)


class TestSpendLimit(Base):
    def test_what_was_held_becomes_what_was_used(self):
        limit = self.limited()
        held = limit.reserve(1000, 4096)
        self.assertEqual(limit.used(), Used(1, 0, 0, 1000 * IN + 4096 * OUT, held.cost))
        limit.settle(held, 70, 30)
        cost = 70 * IN + 30 * OUT
        self.assertEqual(limit.used(), Used(1, 70, 30, cost, cost))

    def test_every_limit_can_be_met_but_not_passed(self):
        cost = 100 * IN + 10 * OUT
        for name, over in (("month", cost), ("day", cost), ("requests", 1), ("session", 110)):
            with self.subTest(name):
                limit = self.limited(name=name, **{name: over})
                limit.check(100, 10)
                limit.reserve(100, 10)
                for refused in (limit.check, limit.reserve):
                    with self.assertRaisesRegex(ProviderLimitReached, "nothing was sent"):
                        refused(1, 0)
                self.assertEqual(limit.used()[::3], (1, cost))
                with self.assertRaises(ProviderLimitReached):
                    self.limited(name=name + "2", **{name: over - 1}).reserve(100, 10)

    def test_a_restart_changes_nothing_and_days_and_months_begin_again(self):
        cost = 10 * IN
        self.limited(day=cost).reserve(10, 0)
        with self.assertRaises(ProviderLimitReached):
            self.limited(day=cost).reserve(10, 0)
        self.day = "2027-01-16"
        self.limited(day=cost).reserve(10, 0)
        self.day = "2027-01-31"
        with self.assertRaisesRegex(ProviderLimitReached, "a month"):
            self.limited(month=2 * cost).reserve(1, 0)
        self.day = "2027-02-01"
        self.limited(month=2 * cost).reserve(10, 0)

    def test_an_answer_after_midnight_corrects_the_day_it_was_counted_on(self):
        limit = self.limited()
        held = limit.reserve(10, 10)
        self.day = "2027-02-01"
        limit.settle(held, 1, 1)
        self.assertEqual(limit.used(), Used(0, 0, 0, 0, 0))
        self.assertEqual(limit.used(held.day)[:3], (1, 1, 1))

    def test_a_session_gets_back_what_was_not_used(self):
        limit = self.limited(session=100)
        limit.settle(limit.reserve(90, 0), 10, 0)
        limit.reserve(90, 0)
        with self.assertRaises(ProviderLimitReached):
            limit.reserve(1, 0)

    def test_many_at_once_cannot_pass_it(self):
        passed = []

        def go():
            with contextlib.suppress(ProviderLimitReached):
                self.limited(day=5 * IN).reserve(1, 0)
                passed.append(1)

        threads = [threading.Thread(target=go) for _ in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual((len(passed), self.limited().used().cost), (5, 5 * IN))

    def test_warnings_at_half_and_four_fifths(self):
        for spent, more, found in ((49, 0, []), (50, 0, ["50%"]), (79, 0, ["50%"]),
                                   (80, 0, ["80%"]), (10, 70, ["80%"])):
            with self.subTest(spent=spent, more=more):
                limit = self.limited(name=str((spent, more)), day=100 * IN)
                limit.reserve(spent, 0)
                said = limit.warnings(more * IN)
                self.assertEqual([line.split()[1] for line in said], found)
                self.assertTrue(all("today" in line for line in said))

    def test_bad_settings_are_refused(self):
        good = (self.path, "azure", 1, 1, 1, 1, 1, 1)
        for at, bad in ((1, " "), (0, ":memory:"), (2, 0), (3, 0), (4, None), (5, 1.5),
                        (6, True), (7, -1)):
            with self.subTest(at=at), self.assertRaises(ProviderConfigurationError):
                SpendLimit(*good[:at], bad, *good[at + 1:])


class TestApprovals(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.approvals = Approvals(lambda: self.now)

    def test_once_exact_and_for_a_short_time(self):
        give, use = self.approvals.give, self.approvals.use
        give("u", {"a": 1}, 300)
        for url, body in (("v", {"a": 1}), ("u", {"a": 2}), ("u", {"a": 1, "b": 1})):
            with self.assertRaises(ProviderNotApproved):
                use(url, body)
        use("u", {"a": 1})
        with self.assertRaises(ProviderNotApproved):
            use("u", {"a": 1})
        give("u", {}, 300)
        self.now = 300.1
        with self.assertRaises(ProviderNotApproved):
            use("u", {})

    def test_another_try_only_if_it_was_given(self):
        for tries, again in ((1, False), (2, True)):
            self.approvals.give("u", {}, 300, tries)
            self.approvals.turned_away("u", {}, self.approvals.use("u", {}))
            if again:
                self.approvals.turned_away("u", {}, self.approvals.use("u", {}))
            with self.assertRaises(ProviderNotApproved):
                self.approvals.use("u", {})


class TestAzure(Base):
    def setUp(self):
        super().setUp()
        self.azure = FakeAzure(self)
        self.limit = self.limited()

    def made(self, **settings):
        return AzureProvider(**{"resource": RESOURCE, "deployment": "nova-chat",
                                "limit": self.limit, "approvals": Approvals(),
                                "key": lambda: KEY, **settings})

    def ask(self, provider=None, messages=ASK):
        provider = provider or self.made()
        provider.approvals.give(provider.url, provider.body(messages))
        return provider.chat(messages)

    def test_what_is_sent_and_where(self):
        provider = self.made()
        self.assertEqual(self.ask(provider), "Hello")
        self.assertEqual(self.azure.urls, [URL])
        self.assertEqual(self.azure.keys, ["Bearer " + KEY])
        self.assertEqual(self.azure.bodies, [{
            "model": "nova-chat", "messages": ASK, "stream": False,
            "max_completion_tokens": 4096}])
        self.assertEqual(provider.last, Tokens(20, 30, 10))
        self.assertEqual(self.limit.used()[:4], (1, 20, 30, 20 * IN + 30 * OUT))

    def test_hidden_reasoning_is_counted_where_gpt_oss_puts_it(self):
        found = answer()
        found["usage"] = {"prompt_tokens": 74, "completion_tokens": 34, "total_tokens": 108,
                          "reasoning_tokens": 18, "audio_prompt_tokens": 0}
        self.azure.reply = lambda body: found
        provider = self.made()
        self.ask(provider)
        self.assertEqual(provider.last, Tokens(74, 34, 18))

    def test_nothing_is_sent_without_an_approval_for_exactly_this(self):
        provider = self.made()
        with self.assertRaises(ProviderNotApproved):
            provider.chat(ASK)
        provider.approvals.give(provider.url, provider.body(ASK))
        with self.assertRaises(ProviderNotApproved):
            provider.chat([{"role": "user", "content": "Hi "}])
        provider.chat(ASK)
        with self.assertRaises(ProviderNotApproved):
            provider.chat(ASK)
        self.assertEqual((len(self.azure.bodies), self.limit.used().requests), (1, 1))

    def test_nothing_is_sent_past_a_limit_or_if_it_can_not_be_recorded(self):
        for limit in (self.limited(requests=0), self.limited(day=MOST - 1),
                      self.limited(month=MOST - 1), self.limited(session=4096)):
            with self.assertRaises(ProviderLimitReached):
                self.ask(self.made(limit=limit))
        with self.assertRaisesRegex(ProviderLimitReached, "over NOVA's limit"):
            self.ask(self.made(max_input_bytes=3), [{"role": "user", "content": "éé"}])
        with open(self.path, "w") as file:
            file.write("this is not a database, it is only text" * 50)
        with self.assertRaises(ProviderLimitReached):
            self.ask()
        self.assertEqual(self.azure.bodies, [])

    def test_each_failure_has_its_own_error_and_cost(self):
        refused = {"error": {"code": "content_filter", "message": KEY}}
        for reply, error, count, cost in (
                ((401, {}, {}), ProviderAuthenticationError, 1, 0),
                ((403, {}, {}), ProviderAuthenticationError, 1, 0),
                ((429, {"Retry-After": "1"}, {}), ProviderRateLimitError, 1, 0),
                ((429, {"x-ms-budget-cause": "budget_exceeded", "Retry-After": "30"}, {}),
                 ProviderBudgetReached, 1, 0),
                ((400, {}, refused), ProviderContentRefused, 1, MOST),
                ((400, {}, b"\xff{"), ProviderError, 1, MOST),
                ((400, {}, {"error": "x"}), ProviderError, 1, MOST),
                ((500, {}, {}), ProviderError, 1, MOST),
                ((302, {"Location": "http://127.0.0.1:9/"}, {}), ProviderProtocolError, 1, MOST),
                ((200, {}, b"not JSON"), ProviderProtocolError, 1, MOST),
                (None, ProviderError, 1, MOST),
                (answer(tokens=None), None, 1, MOST),
                (answer(tokens=(True, 1)), None, 1, MOST),
                (answer(tokens=(0, 1)), None, 1, MOST),
                (answer(tokens=(-4, 1)), None, 1, MOST),
                ({"usage": {"prompt_tokens": 1, "completion_tokens": 1}}, ProviderProtocolError,
                 1, IN + OUT),
                (answer(None, ended="length"), ProviderAnswerCutOff, 1, 20 * IN + 30 * OUT),
                (answer("He", ended="content_filter"), ProviderContentRefused, 1,
                 20 * IN + 30 * OUT)):
            with self.subTest(reply=reply):
                self.azure.reply, before = lambda body: reply, len(self.azure.bodies)
                self.limit = self.limited(name=str(reply)[:200])
                if error:
                    with self.assertRaises(error) as caught:
                        self.ask()
                    if error is ProviderError and reply:
                        self.assertNotIsInstance(caught.exception, ProviderContentRefused)
                else:
                    self.assertEqual(self.ask(), "Hello")
                self.assertEqual(len(self.azure.bodies) - before, 1)  # never tried again
                self.assertEqual(self.limit.used()[::3], (count, cost))

    def test_a_reply_that_breaks_off_or_is_no_http(self):
        for reply in ((200, {"Content-Length": "900"}, b'{"choices": ['),
                      (200, {"Transfer-Encoding": "chunked"}, b"zz")):
            self.azure.reply, self.limit = lambda body: reply, self.limited(name=str(reply))
            with self.subTest(reply), self.assertRaises(ProviderError):
                self.ask()
            self.assertEqual(self.limit.used().cost, MOST)

    def test_many_short_messages_are_counted_too(self):
        provider = self.made()
        few, many = (provider.most(provider.body(ASK * n))[0] for n in (1, 41))
        self.assertEqual(many - few, 40 * (2 + MESSAGE_TOKENS))

    def test_offline_costs_nothing_and_a_timeout_or_ctrl_c_the_most(self):
        for error, count, cost in ((ProviderConnectionError, 0, 0), (ProviderTimeoutError, 1, MOST),
                                   (KeyboardInterrupt, 1, MOST)):
            self.limit = self.limited(name=error.__name__)
            with mock.patch("nova_intelligence.providers.azure.post_json", side_effect=error("x")):
                with self.assertRaises(error):
                    self.ask()
            self.assertEqual(self.limit.used()[::3], (count, cost))

    def test_an_answer_survives_a_failed_correction_which_keeps_the_higher_cost(self):
        provider, add, calls = self.made(), SpendLimit._add, []

        def once(*args):
            calls.append(1)
            if len(calls) > 1:
                raise sqlite3.OperationalError
            add(*args)
        with mock.patch.object(SpendLimit, "_add", once):
            self.assertEqual(self.ask(provider), "Hello")
        self.assertEqual(self.limit.used().cost, MOST)

    def test_only_a_current_token_for_a_model_is_sent(self):
        for wrong, why in (
                (API_KEY, "not an API key"), ("a.b.c", "not an API key"),
                ("x.W10.y", "not an API key"), (token(aud=None), "not for Azure's AI"),
                (token("https://management.azure.com"), "not for Azure's AI"),
                (token("https://ai.azure.com.example"), "not for Azure's AI"),
                (token(["https://ai.azure.com"]), "not for Azure's AI"),
                (token(minutes=-1), "has ended"), (token(exp="never"), "has ended")):
            with self.subTest(why), self.assertRaisesRegex(
                    ProviderConfigurationError, why) as caught:
                self.ask(self.made(key=lambda: wrong))
            self.assertNotIn(wrong, "".join(traceback.format_exception(
                type(caught.exception), caught.exception, caught.exception.__traceback__)))
        self.assertEqual((self.azure.bodies, self.limit.used().requests), ([], 0))
        for right in ("https://ai.azure.com/", "https://cognitiveservices.azure.com"):
            self.assertEqual(self.ask(self.made(key=lambda: token(right))), "Hello")

    def test_the_key_is_in_no_error(self):
        broken = KEY[:9] + "\n" + KEY[9:]
        for key, reply in ((KEY, (401, {}, KEY.encode())), (KEY, (500, {}, KEY.encode())),
                           (broken, answer()), (KEY + "\u2026", answer()), ("", answer())):
            self.azure.reply = lambda body: reply
            with self.assertRaises(ProviderError) as caught:
                self.ask(self.made(key=lambda: key))
            shown = "".join(traceback.format_exception(
                type(caught.exception), caught.exception, caught.exception.__traceback__))
            self.assertNotIn(KEY[:9], shown)
        self.assertNotIn(KEY, repr(vars(self.made())))

    def test_bad_settings_are_refused(self):
        for bad in ({"resource": "a.example.com/"}, {"resource": "x@y"}, {"resource": "-a"},
                    {"resource": "ab\n"}, {"resource": None}, {"deployment": "a/b"},
                    {"deployment": ""}, {"limit": None}, {"approvals": None}, {"key": KEY},
                    {"max_input_bytes": 0}, {"max_output_tokens": True}, {"timeout": 301},
                    {"timeout": float("nan")}, {"options": {"temperature": 3}},
                    {"options": {"tools": []}}, {"options": {"reasoning_effort": "most"}}):
            with self.subTest(bad), self.assertRaises(ProviderConfigurationError):
                self.made(**bad)

    def test_options_are_sent_only_if_they_are_set(self):
        self.ask(self.made(options={"temperature": 0, "reasoning_effort": "low"}))
        self.assertEqual((self.azure.bodies[0]["temperature"],
                          self.azure.bodies[0]["reasoning_effort"]), (0, "low"))


if __name__ == "__main__":
    unittest.main()
