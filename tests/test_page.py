"""The dashboard's page in a real browser, with a stand-in for the model."""
import json
import os
import unittest
from pathlib import Path

from nova_intelligence import command_log
from nova_intelligence.dashboard import server
from nova_intelligence.providers import ProviderConnectionError
from tests import browser
from tests.test_dashboard import PASSWORD, PRIVATE
from tests.test_ask import Local
from tests.test_changes import reply as changed
from tests.test_work import GENERAL, Installed, Slow, WorkBase

PROGRAM = browser.find()
# Windows would show a real one, so the page gets a stand-in that keeps what it was told.
NOTIFY = """
window.sent = [];
window.Notification = class {
  static permission = "%s";
  static async requestPermission() { return Notification.permission = "granted"; }
  constructor(title, about) { this.title = title; this.about = about; this.open = true; sent.push(this); }
  close() { this.open = false; }
};
window.away = false;
document.hasFocus = () => !away;
"""


class TestBrowser(unittest.TestCase):
    def test_github_has_one(self):
        """Or every test below would be skipped there without anyone noticing."""
        if os.environ.get("CI"):
            self.assertIsNotNone(PROGRAM)


@unittest.skipUnless(PROGRAM, "needs Edge or Chrome")
class PageBase(WorkBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.browser = browser.Browser(PROGRAM)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        super().setUp()
        self.server.provider = Installed()

    def open(self, before="", width=1000, sign_in=True):
        self.page = page = self.browser.page(self.server.origin + "/", before, width)
        self.addCleanup(page.close)
        self.addCleanup(lambda: self.assertEqual(page.faults(), []))
        if sign_in:
            self.sign_in()
        return page

    def sign_in(self, password=PASSWORD):
        self.page.run("$('password').value = {}; $('enter').click()".format(json.dumps(password)))
        if password == PASSWORD:
            self.page.wait("!$('inside').hidden && !$('talking').hidden")

    def text(self, id):
        return self.page.run("$('{}').innerText".format(id))

    def seen(self, id):
        return self.page.run("$('{}').getClientRects().length > 0".format(id))

    def says(self, id, words):
        self.page.wait("$('{}').innerText.includes({})".format(id, json.dumps(words)))

    def count_looks(self):
        self.page.run("window.looks = 0; window.real = fetch;"
                      "window.fetch = (...a) => { looks += 1; return real(...a); }; 1")

    def turn_to(self, name, summary):
        self.page.run("document.querySelector('[data-page={}]').click()".format(name))
        self.page.wait("/{}/.test($('summary').textContent)".format(summary))

    def ask(self, request, kind="ask", about=""):
        self.page.run("$('kind').value = {}; $('kind').dispatchEvent(new Event('change'));"
                      "$('request').value = {}; $('about').value = {}; $('send').click()".format(
                          *map(json.dumps, (kind, request, about))))

    def press(self, words, inside="question"):
        self.page.wait("[...$('{}').querySelectorAll('button')].some((b) => !b.disabled && "
                       "b.textContent.startsWith({}))".format(inside, json.dumps(words)))
        self.page.run("[...$('{}').querySelectorAll('button')].find((b) => "
                      "b.textContent.startsWith({})).click()".format(inside, json.dumps(words)))

    def allow(self, tool, code=None):
        self.says("question", "'tool:{}'".format(tool))
        shown = self.text("question")
        self.page.run("$('code').value = {}".format(
            json.dumps(code) if code else "document.querySelector('.code').textContent"))
        self.press("Allow once")
        self.page.wait("!$('question').innerText.includes({})".format(
            json.dumps("'tool:{}'".format(tool))))
        return shown


class TestSigningIn(PageBase):
    def test_a_wrong_password_and_the_right_one(self):
        page = self.open(sign_in=False)
        self.assertEqual((self.seen("sign-in"), self.seen("inside")), (True, False))
        self.sign_in("not the password at all")
        self.says("sign-in-note", "That is not the password.")
        self.assertFalse(self.seen("inside"))
        self.sign_in()
        self.assertEqual(page.run("$('password').value"), "")
        self.assertEqual(page.run("Object.keys(localStorage).length + document.cookie.length"), 0)

    def test_signing_out_clears_the_page(self):
        self.use(Local(PRIVATE))
        page = self.open()
        self.ask(GENERAL)
        self.press("llm")
        self.says("talk", PRIVATE)
        page.run("$('request').value = 'half a thought'; $('leave').click()")
        page.wait("!$('sign-in').hidden")
        self.assertNotIn(PRIVATE, page.run("document.documentElement.outerHTML"))
        self.assertEqual(page.run("$('request').value + sessionStorage.length"), "0")

    def test_being_signed_out_by_nova(self):
        page = self.open()
        self.turn_to("health", "at \\d")
        self.server.signin.sign_out()
        page.run("$('again').click()")
        self.says("sign-in-note", "You were signed out. Sign in again.")
        self.assertEqual(page.run("$('content').childNodes.length"), 0)


class TestAsking(PageBase):
    def test_an_answer_is_only_ever_text(self):
        bad = "<img src=x onerror=\"document.title='owned'\"><b>bold</b>"
        self.use(Local(bad))
        page = self.open()
        self.ask(GENERAL)
        self.press("llm")
        self.says("talk", bad)
        self.assertEqual(page.run("$('talk').querySelectorAll('img, b').length"), 0)
        self.assertEqual(self.text("talk").split("\n")[0], GENERAL)

    def test_a_change_shows_every_line_and_needs_its_codes(self):
        self.use(Local(changed("The rent is 800 euros.")))
        self.open()
        self.ask("Make it 800", "edit", "note.txt")
        self.assertIn("note.txt", self.allow("read_file"))
        shown = self.allow("change_file")
        self.assertIn("-The rent is 700 euros.", shown)
        self.assertIn("+The rent is 800 euros.", shown)
        self.page.wait("!work.busy")
        self.assertEqual(Path(self.note).read_text(encoding="utf-8"), "The rent is 800 euros.")

    def test_refusing(self):
        self.open()
        for refuse in (lambda: self.allow("read_file", "no"), lambda: self.press("Refuse")):
            self.ask("What is the rent?", "read", "note.txt")
            self.says("question", "note.txt")
            refuse()
            self.page.wait("!work.busy")
            self.assertEqual(self.text("question"), "")
        self.assertEqual(self.server.desk._provider.sent, [])

    def test_what_is_being_typed_stays(self):
        page = self.open()
        self.ask("What is the rent?", "read", "note.txt")
        self.says("question", "note.txt")
        page.run("$('code').value = '12'; $('code').focus()")
        self.count_looks()
        page.wait("looks >= 2")
        self.assertEqual(page.run("[$('code').value, document.activeElement.id]"), ["12", "code"])

    def test_a_reload_keeps_the_work(self):
        page = self.open()
        self.ask("What is the rent?", "read", "note.txt")
        self.says("question", "note.txt")
        page.run("window.old = true; location.reload()")
        page.wait("!window.old && document.readyState === 'complete' && "
                  "$('question').innerText.includes('note.txt')")
        self.assertIn("What is the rent?", self.text("talk"))

    def test_waiting_removing_and_stopping(self):
        provider = self.use(Slow("never shown"))
        page = self.open()
        self.ask(GENERAL)
        self.press("llm")
        self.assertTrue(provider.began.wait(20))
        for words in ("second", "third"):
            self.ask(words)
            self.says("waiting", words)
        page.run("window.button = $('waiting').querySelector('button')")
        self.count_looks()
        page.wait("looks >= 2")
        self.assertTrue(page.run("button.isConnected"))  # or it would move from under the pointer
        self.press("Remove", "waiting")
        page.wait("!$('waiting').innerText.includes('second')")
        self.assertIn("third", self.text("waiting"))
        self.press("Remove", "waiting")
        page.wait("$('line').hidden")
        page.run("$('stop').click()")
        page.wait("!work.busy && $('stop').hidden")
        provider.go.set()
        self.assertNotIn("never shown", self.text("talk"))

    def test_the_steps_of_a_job(self):
        provider = self.use(Slow("Dear Ann"))
        self.open()
        self.ask("", "do")
        for step in ("writer: Tell Ann", ""):
            self.page.wait("$('reply') && !$('reply').dataset.old")
            self.page.run("$('reply').value = {}; $('reply').dataset.old = 1".format(
                json.dumps(step)))
            self.press("Answer")
        self.press("Run these steps")
        self.assertTrue(provider.began.wait(20))
        self.says("steps", "Now: ")
        self.assertIn("writer", self.text("steps"))
        provider.go.set()
        self.says("talk", "Dear Ann")

    def test_each_kind_of_work_shows_its_own_boxes(self):
        page = self.open()
        found = page.run("""[...$('kind').options].map(({ value }) => {
            $('kind').value = value; $('about').value = 'old';
            $('kind').dispatchEvent(new Event('change'));
            return [value, !$('about-part').hidden, !$('request-part').hidden, $('about').value]; })""")
        self.assertEqual(found, [[kind, server.KINDS[kind][0] != "no",
                                  server.KINDS[kind][1] != "no", ""] for kind, *_ in found])
        self.assertEqual({kind for kind, *_ in found}, set(server.KINDS))

    def test_a_refusal_is_shown(self):
        self.open()
        self.ask("", "forget", "")
        self.says("ask-note", "Fill in the other box too.")

    def test_choosing_a_model(self):
        self.server.provider = self.use(Installed())
        page = self.open()
        page.wait("$('model').options.length === 2")
        self.assertEqual(page.run("$('model').value"), "small:3b")
        page.run("$('model').value = 'big:7b'; $('model').dispatchEvent(new Event('change'))")
        self.says("model-note", "goes to big:7b")
        self.assertEqual(self.server.provider.model, "big:7b")
        self.server.provider.names = ProviderConnectionError("x")
        page.run("$('model').dispatchEvent(new Event('change'))")
        page.wait("$('model').disabled")


class TestNotifying(PageBase):
    def test_only_while_you_look_away_and_only_that_it_waits(self):
        self.use(Local("fine"))
        page = self.open(NOTIFY % "default")
        page.run("$('tell').click()")
        self.says("tell-note", "Windows notifies you")
        self.assertFalse(self.seen("tell"))
        self.ask(PRIVATE, "read", "note.txt")
        self.says("question", "note.txt")
        self.assertEqual(page.run("sent.length"), 0)  # you are looking at it
        self.press("Refuse")
        page.wait("!work.busy")
        page.run("away = true")
        self.ask(PRIVATE, "read", "note.txt")
        page.wait("sent.length === 1")
        self.assertEqual(page.run("[sent[0].title, sent[0].about, sent[0].open]"),
                         ["NOVA needs your answer",
                          {"body": "Open the dashboard to see what it asks.", "tag": "nova"}, True])
        self.assertEqual(page.run("document.title"), "Your answer is needed - NOVA")
        self.turn_to("health", "at \\d")
        self.assertTrue(self.seen("needs"))
        page.run("sent[0].onclick()")
        page.wait("!$('talking').hidden")
        self.assertIn("note.txt", self.text("question"))
        self.press("Refuse")
        page.wait("!work.busy")
        self.assertEqual(page.run("[sent.length, sent[0].open, document.title]"),
                         [1, False, "NOVA"])

    def test_signing_out_takes_it_back(self):
        page = self.open(NOTIFY % "granted" + "away = true;")
        self.ask("What is the rent?", "read", "note.txt")
        page.wait("sent.length === 1")
        page.run("$('leave').click()")
        page.wait("!$('sign-in').hidden")
        self.assertFalse(page.run("sent[0].open"))

    def test_not_without_your_permission(self):
        for given, note in (("default", ""), ("denied", "blocks NOVA's notifications")):
            page = self.open(NOTIFY % given + "away = true;")
            self.assertEqual(self.seen("tell"), given == "default")
            self.assertIn(note, self.text("tell-note"))
            self.ask("What is the rent?", "read", "note.txt")
            self.says("question", "note.txt")
            self.assertEqual(page.run("sent.length"), 0)
            self.press("Refuse")
            page.wait("!work.busy")

    def test_a_browser_that_has_none(self):
        self.open("delete window.Notification;")
        self.assertFalse(self.seen("tell"))
        self.ask("What is the rent?", "read", "note.txt")
        self.says("question", "note.txt")


class TestLooking(PageBase):
    IN = 2  # signing in is recorded too: once by the set-up and once by the page

    def record(self, name, times=1):
        for _ in range(times):
            command_log.refused(name, None)

    def test_activity_keeps_up_without_being_asked(self):
        self.record("first")
        page = self.open()
        page.run("EVERY.activity = 50")
        self.turn_to("activity", "of {},".format(1 + self.IN))
        page.run("window.line = $('content').querySelector('li')")
        self.count_looks()
        page.wait("looks >= 3")  # so at least two were answered
        self.assertTrue(page.run("line.isConnected"))  # nothing new, so nothing is redrawn
        self.clock.now += 20 * 60
        self.record("second")
        self.says("content", "second")
        self.clock.now += 20 * 60  # looking by itself doesn't keep you signed in
        page.wait("!$('sign-in').hidden")
        self.assertEqual(self.text("content"), "")

    def test_older_entries_stay_put_while_you_read_them(self):
        self.record("many", 60)
        page = self.open()
        page.run("EVERY.activity = 50")
        self.turn_to("activity", "1 to 50 of {},".format(60 + self.IN))
        page.run("$('older').click()")
        self.says("summary", "51 to 62 of 62")
        self.record("later")
        self.count_looks()
        page.run("new Promise((done) => setTimeout(done, 500))")
        self.assertEqual(page.run("looks"), 0)
        self.assertIn("51 to 62 of 62", self.text("summary"))
        page.run("$('newer').click()")
        self.says("summary", "1 to 50 of 63")
        page.run("document.querySelector('[data-show=approved]').click()")
        self.says("summary", "Nothing to show.")

    def test_it_comes_back_after_nova_did_not_answer(self):
        self.record("first")
        page = self.open()
        page.run("EVERY.activity = 50; window.real = fetch")
        self.turn_to("activity", "of {},".format(1 + self.IN))
        page.run("window.fetch = () => Promise.reject(new Error('gone'))")
        self.says("summary", "NOVA isn't answering")
        self.assertEqual(self.text("content"), "")
        page.run("window.fetch = real")
        self.says("content", "first")

    def test_every_page_draws(self):
        self.record("first")
        page = self.open()
        self.turn_to("health", "at \\d")
        for name in ("Model", "Task log", "Sandbox", "ALIA", "CIE's records", "Disk"):
            self.assertIn(name, self.text("content"))
        self.turn_to("records", "No problems found")
        self.assertIn("Last backup", self.text("content"))
        self.turn_to("cie", "only shows")
        self.assertIn("Inquiry router", self.text("content"))
        self.assertEqual(page.run("document.querySelectorAll('[aria-current]').length"), 1)

    def test_it_fits_a_phone(self):
        self.record("a_very_long_name_" * 8)
        page = self.open(width=375)
        self.ask("What is the rent?", "read", "note.txt")
        self.says("question", "note.txt")
        for name, summary in (("ask", "NOVA uses"), ("health", "at \\d"), ("activity", "of \\d"),
                              ("records", "at \\d"), ("cie", "only shows")):
            self.turn_to(name, summary)
            self.assertLessEqual(page.run("document.documentElement.scrollWidth"), 375, name)


if __name__ == "__main__":
    unittest.main()
