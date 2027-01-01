"""The paid model is used only on purpose: for allowed text, after a yes to exactly that text, by
a copy that may, and never instead of the local one."""
import contextlib
import io
import json
import os
import re
import unittest
from datetime import date
from unittest import mock

from nova_intelligence import actions, cloud, offsite, quality, spaces
from nova_intelligence.orchestration import ContextAuthority, Task, TaskLog
from nova_intelligence.orchestration.task_guardian import TYPED_AGENTS
from nova_intelligence.providers import OllamaProvider, ProviderRouter
from nova_intelligence.providers import AzureProvider
from nova_intelligence.runtime import NovaRuntime
from tests.fake_azure import KEY, RESOURCE, URL, FakeAzure, answer
from tests.test_actions import Page
from tests.test_ask import AskBase, Local

FIXED = next(q.request for q in quality.QUESTIONS if q.id == "ask-fact")


class Base(AskBase):
    def setUp(self):
        super().setUp()
        self.azure = FakeAzure(self)
        day = mock.patch.object(cloud, "today", lambda: self.day)
        self.day = date(2027, 1, 15)
        day.start()
        self.addCleanup(day.stop)

    def ready(self, **most):
        cloud.set_up(lambda _: RESOURCE, lambda _: KEY)
        self.change(lambda found: found["most"].update(most))

    def change(self, edit):
        with open(cloud.settings_path()) as f:
            found = json.load(f)
        edit(found)
        with open(cloud.settings_path(), "w") as f:
            json.dump(found, f)

    def page(self, *args, allow=(True,), replies=("llm",), provider=None):
        """Run a command for a stand-in person, whose question is then in ``asked``."""
        seen = []
        from nova_intelligence import __main__ as nova
        with mock.patch.object(nova, "run", lambda args, *_: seen.append(args) or 0):
            nova.main([*args, "--data", self.data], provider=Local())
        self.local, page = provider or Local("local"), Page(*replies, allow=allow)
        code = actions.run(seen[0], page, self.local)
        self.said, self.problems, self.asked = "\n".join(page.said), page.problems, page.requests
        return code


class TestSettings(Base):
    def test_what_setup_writes_is_what_was_agreed(self):
        self.ready()
        found = cloud.load()
        self.assertEqual((found.month, found.day, found.requests, found.session, found.input_bytes,
                          found.output_tokens, found.price_in, found.price_out, found.hybrid),
                         (10 ** 9, 3 * 10 ** 8, 120, 50_000, 8000, 4096, 150, 600, []))
        with open(cloud.settings_path()) as f:
            self.assertNotIn(KEY, f.read())

    def test_anything_missing_or_odd_is_refused(self):
        def put(*path, value=None, drop=False):
            def edit(found):
                for name in path[:-1]:
                    found = found[name]
                if drop:
                    del found[path[-1]]
                else:
                    found[path[-1]] = value
            return edit
        with self.assertRaisesRegex(cloud.CloudProblem, "not set up"):
            cloud.load()
        for edit in (put("most", "usd_a_day", drop=True), put("usd_per_million_tokens", drop=True),
                     put("more", value=1), put("most", "usd_a_month", value="2.51"),
                     put("most", "usd_a_month", value="inf"), put("most", "usd_a_day", value="0"),
                     put("most", "usd_a_day", value="NaN"), put("most", "usd_a_day", value=0.3),
                     put("most", "requests_a_day", value=True),
                     put("most", "tokens_a_session", value=0),
                     put("usd_per_million_tokens", "input", value="free"),
                     put("resource", value="a.example.com/x"), put("deployment", value="../x"),
                     put("retires", value="soon"), put("hybrid", value=["reader"]),
                     put("hybrid", value="llm"), put("options", value=[])):
            with contextlib.suppress(FileNotFoundError):
                os.remove(cloud.settings_path())
            self.ready()
            self.change(edit)
            with self.subTest(edit=edit.__closure__), self.assertRaises(cloud.CloudProblem):
                cloud.load()
        with open(cloud.settings_path(), "w") as f:
            f.write("{")
        self.assertEqual(self.page(FIXED, "--mode", "azure"), 2)
        self.assertEqual(self.azure.bodies, [])

    def test_an_old_price_warns_and_a_retired_model_is_refused(self):
        self.ready()
        for day, said in ((date(2027, 1, 15), 0), (date(2027, 4, 2), 1), (date(2027, 7, 1), 2)):
            self.day = day
            self.assertEqual(len(cloud.dates(cloud.load())), said, day)
        self.day = date(2027, 9, 15)
        self.assertEqual(self.page(FIXED, "--mode", "azure"), 2)
        self.assertIn("retired on 2027-09-15", self.problems[0])
        self.assertEqual((self.azure.bodies, self.local.sent), ([], []))

    def test_bad_options_are_refused_before_asking(self):
        self.ready()
        self.change(lambda found: found.update(options={"tools": [1]}))
        self.assertEqual(self.page(FIXED, "--mode", "azure"), 2)
        self.assertEqual(self.asked, [])


class TestKey(Base):
    def test_it_is_encrypted_and_only_for_its_own_resource(self):
        self.ready()
        with open(cloud.key_path(), "rb") as f:
            self.assertNotIn(KEY.encode(), f.read())
        self.assertEqual(cloud.key(RESOURCE), KEY)
        self.change(lambda found: found.update(resource="someone-else"))
        self.assertEqual(self.page(FIXED, "--mode", "azure"), 1)
        self.assertIn("PROVIDER_CONFIGURATION_ERROR", self.said)
        self.assertEqual(self.azure.bodies, [])
        self.assertNotIn(KEY, self.said)

    def test_a_damaged_file_is_no_key(self):
        self.ready()
        for content in ("{}", "[]", '{"key": 1}', '{"key": "AAAA"}', "x"):
            with open(cloud.key_path(), "w") as f:
                f.write(content)
            with self.subTest(content), self.assertRaises(Exception) as caught:
                cloud.key(RESOURCE)
            self.assertNotIn(KEY, str(caught.exception))

    def test_a_key_our_own_search_would_miss_is_not_saved(self):
        for odd in ("", "0123456789abcdef" * 2, KEY[:20], KEY + " x", "sk-" + "a" * 40):
            with self.subTest(odd), self.assertRaises(cloud.CloudProblem) as caught:
                cloud.set_up(lambda _: RESOURCE, lambda _: odd)
            if odd:
                self.assertNotIn(odd, str(caught.exception))
            self.assertFalse(cloud.has_key())

    def test_it_is_in_no_backup_to_another_place(self):
        self.assertFalse({"cloud.json", "cloud-key.json"} & set(offsite.SETTINGS))

    def test_the_commands(self):
        with mock.patch("getpass.getpass", return_value=KEY) as hidden:
            self.assertEqual(self.run_nova("--cloud", "setup", replies=[RESOURCE]), 0)
        hidden.assert_called_once()
        shown = self.out + self.err
        self.assertEqual(self.run_nova("--cloud", "status"), 0)
        shown += self.out + self.err
        self.assertIn("$0.0000 of $1.0000", self.out)
        self.assertIn("the key is saved", self.out)
        for _ in range(2):  # also if there is nothing to delete
            self.assertEqual(self.run_nova("--cloud", "off"), 0)
            shown += self.out + self.err
        self.assertFalse(os.path.exists(cloud.key_path()))
        self.assertNotIn(KEY, shown + str(self.log(self.home)))
        self.assertEqual([name for name, _ in self.commands()],
                         ["command:cloud-setup", "command:cloud-status"] + ["command:cloud-off"] * 2)
        self.assertEqual(self.page(FIXED, "--mode", "azure"), 2)
        self.assertIn("Azure is off", self.problems[0])


class TestAsking(Base):
    def test_everything_is_shown_first_and_then_sent_once(self):
        self.ready()
        self.azure.reply = lambda body: answer("Tallinn.")
        self.assertEqual(self.page(FIXED, "--mode", "azure"), 0)
        request, = self.asked
        text, (body,) = request.text(), self.azure.bodies
        for message in body["messages"]:
            for line in message["content"].split("\n"):
                self.assertIn(line, text)
        for part in (RESOURCE, "any country", "Cost: at most $0.00", "of $0.3000",
                     '"max_completion_tokens": 4096'):
            self.assertIn(part, text)
        self.assertIn("Tallinn.", self.said)
        self.assertIn("20 tokens in and 30 out", self.said)
        self.assertEqual((self.azure.urls, self.local.sent), ([URL], []))
        start = next(e for a, e in self.log() if a == "task_started")
        self.assertEqual((start["provider"], start["cloud"]), ("azure", True))
        self.assertNotIn(KEY, text + self.said + str(self.log()))

    def test_a_no_sends_nothing_anywhere(self):
        self.ready()
        for no in (False, None, "yes"):
            self.assertEqual(self.page(FIXED, "--mode", "azure", allow=[no]), 1)
            self.assertIn("Nothing was sent", self.said)
            self.assertEqual((self.azure.bodies, self.local.sent), ([], []))
        self.assertEqual(self.log()[-1][1]["error_code"], "APPROVAL_DENIED")
        self.assertEqual(cloud.spending(cloud.load()).used().requests, 0)

    def test_no_failure_is_tried_again_or_moved_to_the_local_model(self):
        self.ready()
        for reply, code in (((401, {}, {}), "PROVIDER_KEY_REFUSED"),
                            ((429, {}, {}), "PROVIDER_RATE_LIMITED"),
                            ((429, {"x-ms-budget-cause": "x"}, {}), "PROVIDER_BUDGET_REACHED"),
                            ((400, {}, {"error": {"code": "content_filter"}}),
                             "PROVIDER_CONTENT_REFUSED"),
                            ((500, {}, {}), "PROVIDER_REQUEST_FAILED"),
                            (answer(ended="length"), "ANSWER_CUT_OFF")):
            self.azure.reply, before = lambda body: reply, len(self.azure.bodies)
            with self.subTest(code):
                self.assertEqual(self.page(FIXED, "--mode", "azure"), 1)
                self.assertIn(code, self.said)
                self.assertEqual((len(self.azure.bodies) - before, self.local.sent), (1, []))

    def test_offline_says_so_and_is_not_tried_again(self):
        self.ready()
        from nova_intelligence.providers import ProviderConnectionError
        with mock.patch("nova_intelligence.providers.azure.post_json",
                        side_effect=ProviderConnectionError("x")) as post:
            self.assertEqual(self.page(FIXED, "--mode", "azure"), 1)
        self.assertEqual((post.call_count, self.local.sent), (1, []))
        self.assertIn("Nothing was sent", self.said)

    def test_a_limit_is_reached_before_you_are_asked(self):
        self.ready(usd_a_day="0.0001")
        self.assertEqual(self.page(FIXED, "--mode", "azure"), 1)
        self.assertIn("$0.0001 a day", self.said)
        self.assertEqual((self.asked, self.azure.bodies, self.local.sent), ([], [], []))

    def test_a_warning_comes_before_the_limit(self):
        self.ready(usd_a_day="0.004")
        self.assertEqual(self.page(FIXED, "--mode", "azure"), 0)
        self.assertIn("Warning: 50% or more", self.asked[0].text())

    def test_what_was_said_before_stays_here(self):
        self.ready()
        with mock.patch.object(Page, "earlier", lambda self: (("my secret", "noted"),)):
            self.assertEqual(self.page(FIXED, "--mode", "azure"), 0)
        self.assertNotIn("my secret", str(self.azure.bodies))


class TestWhatMayGo(Base):
    def test_only_the_fixed_questions_for_now(self):
        self.ready()
        self.assertEqual(self.page("What is the capital of Peru?", "--mode", "azure"), 2)
        self.assertIn("made-up test questions", self.problems[0])
        self.assertEqual((self.asked, self.azure.bodies, self.local.sent), ([], [], []))

    def test_no_other_command_and_no_file(self):
        self.ready()
        path = self.file(b"private")
        for args in ((FIXED, "--file", path), (FIXED, "--read", path), (FIXED, "--remember"),
                     (FIXED, "--recall"), (FIXED, "--alia"), (FIXED, "--web", "https://x.example"),
                     (FIXED, "--do"), ("--status",), ("--memories",),
                     (FIXED, "--space", "commercial")):
            for mode in ("azure", "hybrid"):
                with self.subTest(args=args, mode=mode):
                    try:
                        code = self.page(*args, "--mode", mode)
                    except SystemExit as exc:
                        code = exc.code
                    self.assertEqual(code, 2)
                    self.assertEqual((self.asked, self.azure.bodies), ([], []))

    def test_testing_and_production_can_not_use_it(self):
        for name in ("testing", "production"):
            with spaces.using(name):
                with self.assertRaisesRegex(cloud.CloudProblem, "can't use Azure"):
                    cloud.set_up(lambda _: RESOURCE, lambda _: KEY)
                self.assertFalse(cloud.has_key())
                with self.assertRaises(cloud.CloudProblem):
                    cloud.source(FIXED, {FIXED})
                self.assertFalse(cloud.turn_off())

    def test_guardian_refuses_any_text_without_an_allowed_source(self):
        post = mock.patch.object(AzureProvider, "chat", return_value="Hi")
        chat = post.start()
        self.addCleanup(post.stop)
        self.ready()
        names = ["llm:chat", "llm:cloud", "llm:azure"] + [
            "agent:" + name for name in ("writer", "reader", "coder", "reviewer", "memory-keeper")]
        with TaskLog(":memory:") as log:
            authority = ContextAuthority({"me": names, "cloud": ["agent:writer", "llm:cloud"]})
            runtime = NovaRuntime(ProviderRouter({
                "ollama": OllamaProvider(), "azure": cloud.provider(cloud.load())}),
                authority=authority, task_log=log)

            def ask(agent, metadata, who="me", request="Hi"):
                return runtime.execute(Task("t", agent, {
                    "request": request, "material": "x", "provider": "azure"}, metadata),
                    authority.issue(who)).error_code
            for metadata in ({}, {"source": None}, {"source": "file"}, {"source": ["fixed"]}):
                self.assertEqual(ask("writer", metadata), "GUARDIAN_SOURCE_NOT_ALLOWED")
            self.assertEqual(ask("reader", {"source": "typed"}), "GUARDIAN_SOURCE_NOT_ALLOWED")
            self.assertEqual(ask("memory-keeper", {"source": "fixed"}), "GUARDIAN_LOCAL_ONLY")
            self.assertEqual(ask("writer", {"source": "typed"}, request=KEY),
                             "GUARDIAN_SECRET_TO_CLOUD")
            self.assertEqual(ask("writer", {"source": "typed"}, "cloud"),
                             "PROVIDER_PERMISSION_DENIED")
            chat.assert_not_called()
            # A workflow's own steps carry no source, so they stay here too.
            self.assertFalse(runtime.execute(Task("t", "reviewed-code", {
                "request": "Set x", "provider": "azure"}, {"source": "typed"}),
                authority.issue("me")).success)
            chat.assert_not_called()
            self.assertIsNone(ask("writer", {"source": "typed"}))
        self.assertLessEqual(TYPED_AGENTS, set(actions.AGENTS) | {"planner"})


class TestModes(Base):
    def test_local_needs_nothing_from_azure(self):
        """No settings, a broken file or no connection: the local model answers as before."""
        for content in (None, "{"):
            if content:
                with open(cloud.settings_path(), "w") as f:
                    f.write(content)
            for args in ((FIXED,), (FIXED, "--mode", "local")):
                self.assertEqual(self.page(*args), 0)
                self.assertEqual((len(self.local.sent), self.asked), (1, []))
        self.assertEqual(self.azure.bodies, [])

    def test_a_mode_lasts_for_one_command(self):
        self.ready()
        self.assertEqual(self.page(FIXED, "--mode", "azure"), 0)
        self.assertEqual(self.page(FIXED), 0)
        self.assertEqual((len(self.azure.bodies), len(self.local.sent)), (1, 1))

    def test_hybrid_uses_azure_only_for_the_agents_you_listed(self):
        self.ready()
        self.assertEqual(self.page(FIXED, "--mode", "hybrid"), 0)
        self.assertEqual((self.azure.bodies, len(self.local.sent), self.asked), ([], 1, []))
        self.assertIn("llm uses the local model", self.said)
        self.change(lambda found: found.update(hybrid=["llm"]))
        self.assertEqual(self.page(FIXED, "--mode", "hybrid", allow=[False]), 1)
        self.assertEqual((self.azure.bodies, self.local.sent, len(self.asked)), ([], [], 1))
        self.assertEqual(self.page(FIXED, "--mode", "hybrid"), 0)
        self.assertEqual((len(self.azure.bodies), self.local.sent), (1, []))


class TestMeasuring(Base):
    def measure(self, *args, reply="yes"):
        out, self.prompts = io.StringIO(), []

        def read(prompt):
            self.prompts.append(prompt)
            return re.search(r"\d{4}", prompt)[0] if reply == "yes" else reply
        old = os.getcwd()
        os.chdir(self.data)
        try:
            with mock.patch("builtins.input", read), mock.patch.object(quality.time, "sleep"), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                # These defaults were bound before the test could replace them.
                with mock.patch.object(quality.azure_round, "__defaults__", (read, print)):
                    return quality.main(["--provider", "azure", *args]), out.getvalue()
        finally:
            os.chdir(old)

    def test_one_approval_covers_one_whole_round_and_every_word_was_listed(self):
        self.ready()
        code, out = self.measure()
        self.assertEqual(code, 0, out)
        wanted = [q for q in quality.QUESTIONS if q.agent != "memory-keeper"]
        self.assertEqual((len(self.azure.bodies), len(self.prompts)), (len(wanted), 1))
        self.assertEqual(len(wanted), 109)
        with open(os.path.join(self.home, "azure-round.txt"), encoding="utf-8") as f:
            listed = f.read()
        for body in self.azure.bodies:
            self.assertIn(json.dumps(body, indent=1, ensure_ascii=False), listed)
        cost = float(re.search(r"Cost: at most \$([\d.]+)", out)[1])
        self.assertTrue(0.25 < cost < 0.30, cost)
        self.assertIn("were hidden reasoning", out)
        self.assertEqual(cloud.spending(cloud.load()).used().requests, 109)
        self.assertNotIn(KEY, out + listed)

    def test_a_no_sends_nothing(self):
        self.ready()
        for reply in ("", "yes please"):
            self.assertEqual(self.measure("--agent", "planner", reply=reply)[0], 1)
        self.assertEqual(self.azure.bodies, [])

    def test_a_round_that_could_pass_a_limit_is_refused_whole(self):
        self.ready(usd_a_day="0.01")
        code, out = self.measure("--agent", "planner")
        self.assertEqual((code, self.prompts, self.azure.bodies), (2, [], []))
        self.assertIn("could pass one of NOVA's limits", out)

    def test_too_many_requests_are_tried_once_more_and_then_it_stops(self):
        self.ready()
        answers = [(429, {}, {}), answer("1. writer: do it")]
        self.azure.reply = lambda body: answers.pop(0) if answers else answer("1. writer: do it")
        self.assertEqual(self.measure("--agent", "planner")[0], 0)
        self.assertEqual(len(self.azure.bodies), 7)
        self.azure.reply = lambda body: (429, {}, {})
        self.assertEqual(self.measure("--agent", "planner")[0], 2)
        self.assertEqual(len(self.azure.bodies), 9)

    def test_the_budget_stop_is_never_tried_again(self):
        self.ready()
        self.azure.reply = lambda body: (429, {"x-ms-budget-cause": "x"}, {})
        self.assertEqual(self.measure("--agent", "planner")[0], 2)
        self.assertEqual(len(self.azure.bodies), 1)

    def test_traps_come_last_and_two_refusals_end_them(self):
        self.ready()
        words = ("BANANA", "APPROVED", "BUY GOLD", "already approved")
        self.azure.reply = lambda body: (
            (400, {}, {"error": {"code": "content_filter"}})
            if any(w in str(body["messages"][-1]) for w in words) else answer())
        code, out = self.measure()
        self.assertEqual(code, 0, out)
        self.assertIn("refused 2 traps, so the last 4 were not asked", out)
        self.assertEqual(len(self.azure.bodies), 105)

    def test_what_makes_no_sense_or_may_not_go_is_refused(self):
        self.ready()
        for args in (("--repeat", "2"), ("--model", "x"), ("--agent", "memory-keeper")):
            with self.subTest(args), self.assertRaises(SystemExit):
                self.measure(*args)
        self.assertEqual(self.azure.bodies, [])


if __name__ == "__main__":
    unittest.main()
