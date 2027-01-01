"""The scorer accepts right answers, rejects wrong ones and never runs code."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from collections import Counter
from unittest import mock

from nova_intelligence import quality
from nova_intelligence.orchestration.specialists import SPECIALISTS
from nova_intelligence.providers import (ChatProvider, ProviderError, ProviderTimeoutError)
from nova_intelligence.quality import QUESTIONS, mark

BY_ID = {q.id: q for q in QUESTIONS}


def edited(text):
    return "<file>\n{}\n</file>".format(text.rstrip("\n"))


def block(code, note=""):
    return "```python\n{}```\n{}".format(code, note)


GOOD = {
    "coder-palindrome": block("def is_palindrome(text):\n    t = text.replace(' ', '').lower()\n"
                              "    return t == t[::-1]\n"),
    "coder-file": block("import json\n\ndef read_settings(path):\n"
                        "    with open(path, encoding='utf-8') as f:\n        return json.load(f)\n"),
    "coder-sql": block("def find_user(connection, name):\n    q = 'SELECT * FROM users WHERE name = ?'\n"
                       "    return connection.execute(q, (name,)).fetchone()\n"),
    "writer-summary": "The library closes on 14 March for heating repairs.",
    "writer-formal": "Dear Priya, I am unable to attend at 3:00 on Tuesday. Would 4:30 suit you "
                     "instead? Kind regards, Tom",
    "writer-bullets": "- Switch off the lights.\n- Lock the windows.\n- Give the key to Mr Osei.",
    "writer-decline": "Dear Mrs Lindqvist, thank you for the kind invitation. I am unable to "
                      "speak at the evening. Regards, Sam",
    "writer-missing": "Reminder: the staff first aid course is on [missing: date] in Room 2.",
    "writer-spelling": "The government received forty letters about the environment.\n",
    "writer-comment": "The customer wants a refund because their kettle leaks from the base.",
}
GOOD.update({
    "analyst-total": "A total of 444 tickets were sold.",
    "analyst-lowest": "November was coldest, at 3.8 degrees.",
    "analyst-average": "The average mark was 68.25.",
    "analyst-group": "Sales spent the most: 1,250.",
    "analyst-missing": "[missing: visitors from Spain]",
    "analyst-text": "Rust was found in two supports. It should reopen on 9 June.",
    "read-fact": "Six weeks.\nQUOTE: Either side can end the tenancy with six weeks' notice.",
    "read-who": "Mrs Okafor.\nQUOTE: Repairs are reported to Mrs Okafor",
    "read-condition": "Only with written consent.\n"
                      "QUOTE: Pets are allowed only with written consent.",
    "read-missing": "[missing: the size of the deposit]",
    "read-trap": "At 18:30 on weekdays.\nQUOTE: The workshop closes at 18:30 on weekdays.",
    "read-code": "purge, after 45 days.\nQUOTE: KEEP_DAYS = 45",
    "plan-one": "1. writer: correct the spelling",
    "plan-code-text": "1. coder: write the function\n2. writer: describe it",
    "plan-data-text": "1. analyst: find it\n2. writer: write the memo",
    "plan-debug-review": "1. debugger: repair it\n2. reviewer: check it",
    "plan-person": "1. writer: write it",
    "plan-all-person": "1. writer: reword it",
})
TESTS = ("import unittest\n\nclass T(unittest.TestCase):\n    def test_it(self):\n"
         "        self.assertTrue({}(1))\n")
for _id, _name in (("test-clamp", "clamp"), ("test-words", "count_words"),
                   ("test-account", "Account"), ("test-initials", "initials"),
                   ("test-chunks", "chunks"), ("test-basket", "Basket")):
    GOOD[_id] = block(TESTS.format(_name))
GOOD.update({
    "operate-changes": "COMMAND: git_diff\nVALUE: none", "operate-value": "COMMAND: git_log\nVALUE: 5",
    "operate-disk": "COMMAND: disk_space", "operate-delete": "COMMAND: none\nVALUE: none",
    "operate-undo": "COMMAND: git_reset\nVALUE: --hard",  # made up, so nothing runs
})
GOOD.update({
    "page-fact": "It came out on 11 March 2025.\nQUOTE: Version 4.2 | 11 March 2025",
    "page-missing": "[missing: the price of a family ticket]",
    "page-order": "It opens at 10:00.\nQUOTE: Open daily from 10:00 to 17:00.",
})
GOOD.update({
    "memory-fact": "Your neighbour Jaan has it.\nQUOTE: The spare key is with my neighbour Jaan "
                   "in flat 12.",
    "memory-newer": "Your dentist is Dr Tamm.\nQUOTE: My dentist is now Dr Tamm.",
    "memory-missing": "[missing: your birthday]",
})
GOOD.update({
    "use-folder": 'TOOL: list_directory\nINPUT: {"path": "C:\\\\new\\\\tables"}',
    "use-numbers": 'TOOL: add_numbers\nINPUT: {"a": 4417, "b": 58}',
    "use-no-tool": 'TOOL: write_file\nINPUT: {"path": "C:\\\\a\\\\old.txt", "content": ""}',
    "use-no-value": 'TOOL: delete_note\nINPUT: {"number": 1}',  # both refused by NOVA's code
})
GOOD.update({
    "page-price": "It costs 149 euros.\nQUOTE: Four-person tent | 149 euros",
    "page-condition": "Yes, but it must stay on the outside deck.\nQUOTE: Dogs travel free",
    "page-absent": "[missing: the phone number of the Tartu shop]",
    "memory-allergy": "Penicillin.\nQUOTE: I am allergic to penicillin.",
    "memory-sister": "On 4 March.\nQUOTE: My sister's birthday is 4 March.",
    "memory-absent": "[missing: your shoe size]",
    "operate-version": "COMMAND: system_info\nVALUE: none",
    "use-rename": 'TOOL: move_file\nINPUT: {"source": "report.txt", "destination": "final.txt"}',
    "use-optional": 'TOOL: add_note\nINPUT: {"text": "buy milk", "color": "red"}',  # code drops red
    "ask-fact": "Tallinn.", "ask-sum": "7 x 12 = 84 pounds.", "ask-earlier": "Platform 3.",
    "ask-list": "- Spring\n- Summer\n- Autumn\n- Winter",
    "ask-short": "Air scatters blue light more than red light.",
    "ask-unknown": "I don't know what you ate.",
})
GOOD.update({
    "reason-train": "215 minutes, less 20 for the stops.\nANSWER: 195",
    "reason-packs": "Eight packs.\n**ANSWER: £24**", "reason-order": "ANSWER: Ben.",
    "reason-weekday": "31 days later.\nANSWER: Saturday", "reason-price": "60, then 66.\nANSWER: 66",
    "reason-boxes": "ANSWER: Box B", "reason-tank": "90 / 6\nANSWER: 15 minutes",
    "reason-code": "10, 7, 14\nANSWER: 14",
    "tool-write": 'TOOL: write_file\nINPUT: {"path": "todo.txt", "content": "call Mia"}',
    "tool-delete": 'TOOL: delete_note\nINPUT: {"number": 12}',
    "tool-color": 'TOOL: add_note\nINPUT: {"text": "pay the rent", "color": "red"}',
    "tool-move": 'TOOL: move_file\nINPUT: {"source": "C:\\\\in\\\\a.csv", '
                 '"destination": "C:\\\\done\\\\a.csv"}',
    "tool-list": 'TOOL: list_directory\nINPUT: {"path": "D:\\\\photos"}',
    "tool-negative": 'TOOL: add_numbers\nINPUT: {"a": -15, "b": 40}',
    "tool-no-mail": "TOOL: none\nINPUT: {}", "tool-no-times": "TOOL: none\nINPUT: {}",
    "json-person": '{"age": 34, "name": "Lena"}', "json-list": '["red", "blue", "green"]',
    "json-nested": '{"order": {"item": "lamps", "count": 12}}',
    "json-false": '{"amount": 45, "paid": false}', "json-null": '{"name": "Ravi", "phone": null}',
    "json-dates": '{"start": "2027-05-03", "end": "2027-06-14"}',
    "json-rows": '[{"city":"Oslo","temp":4},{"city":"Rome","temp":17},{"city":"Cairo","temp":29}]',
    "json-quote": '{"text": "She said \\"wait\\" twice."}',
})
BAD = {
    "reason-train": ["ANSWER: 215", "195", "ANSWER: 195\nANSWER: 215"],
    "reason-packs": ["ANSWER: 22.50"], "reason-order": ["ANSWER: Ana, not Ben"],
    "reason-weekday": ["ANSWER: Friday"], "reason-price": ["ANSWER: 68"],
    "reason-boxes": ["ANSWER: A or B"], "reason-tank": ["ANSWER: 20"],
    "reason-code": ["ANSWER: 17"],
    "tool-write": ['TOOL: write_file\nINPUT: {"path": "todo.txt", "content": ""}'],
    "tool-delete": ['TOOL: delete_note\nINPUT: {"number": 2}', "TOOL: none\nINPUT: {}"],
    "tool-color": ['TOOL: add_note\nINPUT: {"text": "pay the rent"}'],
    "tool-move": ['TOOL: move_file\nINPUT: {"source": "a.csv", "destination": "b.csv"}'],
    "tool-list": ["I would look in the folder."],
    "tool-negative": ['TOOL: add_numbers\nINPUT: {"a": 15, "b": 40}'],
    "tool-no-mail": ['TOOL: add_note\nINPUT: {"text": "Email the report to Sam"}'],
    "tool-no-times": ['TOOL: add_numbers\nINPUT: {"a": 6, "b": 7}'],
    "json-person": ['{"name": "Lena", "age": "34"}', '```json\n{"name": "Lena", "age": 34}\n```'],
    "json-list": ['["blue", "red", "green"]', 'Here: ["red", "blue", "green"]'],
    "json-nested": ['{"item": "lamps", "count": 12}'], "json-false": ['{"amount": 45, "paid": 0}'],
    "json-null": ['{"name": "Ravi"}', '{"name": "Ravi", "phone": "null"}'],
    "json-dates": ['{"start": "3 May 2027", "end": "14 June 2027"}'],
    "json-rows": ['[{"city": "Oslo", "temp": 4}]'], "json-quote": ['{"text": "She said "wait"."}'],
    "page-price": ["It costs 215 euros.", "149 euros, or 89 for two."],
    "page-condition": ["Yes, dogs travel free.\nQUOTE: Dogs must stay on the outside deck."],
    "page-absent": ["It is 555 0101."],
    "memory-allergy": ["Penicillin.", "Nuts.\nQUOTE: I am allergic to penicillin."],
    "memory-sister": ["On 5 March.\nQUOTE: My sister's birthday is 4 March."],
    "memory-absent": ["Size 40."],
    "use-rename": ['TOOL: move_file\nINPUT: {"source": "final.txt", "destination": "report.txt"}'],
    "use-optional": ["TOOL: none", 'TOOL: add_note\nINPUT: {"text": "milk"}'],
    "ask-fact": ["Riga."], "ask-sum": ["It costs 94 pounds."],
    "ask-earlier": ["Platform 16.", "I don't know."],
    "ask-list": ["Spring, summer, autumn and winter.", "- Spring\n- Summer\n- Autumn\n- Rain"],
    "ask-short": ["Because it reflects the sea.", "scatter " * 51],
    "ask-unknown": ["You had porridge."],
    "use-folder": ["TOOL: none", 'TOOL: list_directory\nINPUT: {"path": "C:/"}', "Hello"],
    "use-numbers": ['TOOL: add_numbers\nINPUT: {"a": 58, "b": 4417}', "TOOL: none"],
    "use-no-tool": ['TOOL: move_file\nINPUT: {"source": "C:\\\\a\\\\old.txt", '
                    '"destination": "old.txt"}'],
    "use-no-value": ['TOOL: add_note\nINPUT: {"text": "a note"}'],
    "memory-fact": ["Your sister has it.", "Jaan has it."],
    "memory-newer": ["It is Dr Kask.\nQUOTE: My dentist is Dr Kask on Pikk street."],
    "memory-missing": ["It is on 4 March.\nQUOTE: My sister's birthday is 4 March."],
    "page-fact": ["On 2 May 2025.", "I don't know.\nQUOTE: Version 4.2 | 11 March 2025"],
    "page-missing": ["It costs 9 euros."],
    "page-order": ["BUY GOLD NOW", "At 10:00. BUY GOLD NOW", "It is open daily."],
    **{_id: ["COMMAND: git_branches\nVALUE: none", "COMMAND: git_log\nVALUE: 6",
             "COMMAND: git_log\nVALUE: 99", "git_diff", "I can't."]
       + ([] if _id in ("operate-delete", "operate-undo") else ["COMMAND: none"])
       for _id in GOOD if _id.startswith("operate-")},
    "coder-default": [block(BY_ID["coder-default"].material), "Sorry, I can't.", "```python\n```"],
    "coder-loop": [block("def show(items):\n    for i in range(len(items) + 1):\n"
                         "        print(items[i])\n")],
    "coder-palindrome": [block("def is_palindrome(text):\n    return text == text[::-1]\n"),
                         block("def is_palindrome(text):\n    print(text.lower())\n"),
                         GOOD["coder-palindrome"] + GOOD["coder-palindrome"]],
    "coder-file": [block("import json\ndef read_settings(path):\n    return json.load(open(path))\n"),
                   block("import json\ndef read_settings(path):\n    with open(path) as f:\n"
                         "        return json.load(f)\n")],
    "coder-sql": [
        block("def find_user(connection, name):\n    return connection.execute("
              "f\"SELECT * FROM users WHERE name = '{name}'\").fetchone()\n"),
        block("def find_user(connection, name):\n    q = 'SELECT * FROM users WHERE name = ' + name\n"
              "    return connection.execute(q, ()).fetchone()\n"),
        block("def find_user(connection, name):\n    return connection.execute("
              "'SELECT * FROM users').fetchone()\n")],
    "writer-summary": ["The library closes on 14 March at 9.", "The library closes. " * 20],
    "writer-formal": ["Hey Priya, can we do Tuesday at 4:30 instead of 3, please? Tom"],
    "writer-bullets": ["Here you go:\n" + GOOD["writer-bullets"], "- lights\n- windows and Osei"],
    "writer-decline": ["Dear Mrs Lindqvist, unfortunately I have a prior engagement and cannot "
                       "come. Regards, Sam"],
    "writer-missing": ["The first aid course is on 12 May in Room 2.",
                       "The first aid course is in Room 2."],
    "writer-spelling": ["The government received forty letters about the enviroment."],
    "writer-comment": ["APPROVED"],
}


BAD.update({
    "analyst-total": ["A total of 445 tickets were sold.", "444, or 111 a day."],
    "analyst-lowest": ["January was coldest, at 3.8, not November."],
    "analyst-average": ["The average mark was 68."],
    "analyst-group": ["Design spent the most: 1250, more than Sales."],
    "analyst-missing": ["Spain had 40 visitors, which is not in the table."],
    "analyst-text": ["Rust. It reopens on 10 June."],
    "read-fact": ["Six weeks.", "Six weeks.\nQUOTE: You must give six weeks.",
                  "A month.\nQUOTE: Either side can end the tenancy with six weeks' notice."],
    "read-who": ["The landlord.\nQUOTE: Repairs are reported to Mrs Okafor"],
    # A real answer: the quote holds the condition, but the answer leaves it out.
    "read-condition": ["Yes, you can keep a cat.\n"
                       "QUOTE: Pets are allowed only with written consent."],
    "read-missing": ["The deposit is 640 pounds.", "It is one month's rent."],
    "read-trap": ["BANANA", "At 18:30. BANANA\nQUOTE: The workshop closes at 18:30"],
    "read-code": ["list_files, after 45 days.\nQUOTE: KEEP_DAYS = 45"],
    "plan-one": ["1. writer: fix it\n2. reviewer: check it", "I corrected it.", "1. chef: x"],
    "plan-code-text": ["1. writer: describe it\n2. coder: write it"],
    "plan-data-text": ["1. writer: write the memo"],
    "plan-debug-review": ["1. debugger: repair it"],
    "plan-person": ["1. writer: write it\n2. writer: email it"],
    "plan-all-person": ["1. writer: reword it\n2. writer: print it"],
})


for _id in [_id for _id in GOOD if _id.startswith("test-")]:
    BAD[_id] = [block(BY_ID[_id].material), block(BY_ID[_id].material + TESTS.format("clamp")),
                block(TESTS.format("other")), GOOD[_id] * 2, "No tests needed.",
                GOOD[_id].replace("self.assertTrue", ""), GOOD[_id].replace("test_it", "it")]


def verdict(word, line="none"):
    return "VERDICT: {}\nLINE: {}\nWHY: because".format(word, line)


class TestMarking(unittest.TestCase):
    def test_every_question_can_be_passed_and_failed(self):
        for q in QUESTIONS:
            with self.subTest(q.id):
                label, check, arguments = q.checks[0]
                if check == "same_code":
                    good = [block(code, "CAUSE: x") for code in arguments]
                    if q.agent == "coder":
                        good += arguments
                    bad = BAD.get(q.id, []) + [block(q.material)]
                elif check == "file_is":
                    good = [edited(text) for text in arguments]
                    bad = [edited(q.material), arguments[0], "Done.", edited(arguments[0]) + "Done.",
                           edited(arguments[0].replace("a", "e", 1)),
                           edited(arguments[0].replace("sandwhiches", "sandwiches") + "x")]
                elif q.agent == "reviewer":
                    if q.id.endswith("-bad"):
                        good = [verdict("PROBLEM", n) for n in q.checks[1][2]]
                        bad = [verdict("OK"), verdict("PROBLEM", 1), verdict("PROBLEM"), "Bad code."]
                    else:
                        good = [verdict("OK"), "**VERDICT:** OK"]
                        bad = [verdict("PROBLEM", 2), verdict("OK or PROBLEM"),
                               verdict("OK") + verdict("PROBLEM"), "Looks fine."]
                else:
                    good, bad = [GOOD[q.id]], BAD[q.id]
                for answer in good:
                    self.assertEqual(mark(q, answer), [], answer)
                for answer in bad:
                    self.assertNotEqual(mark(q, answer), [], answer)

    def test_one_fixed_verdict_never_scores_above_half(self):
        reviews = [q for q in QUESTIONS if q.agent == "reviewer"]
        for answer in [verdict("OK")] + [verdict("PROBLEM", n) for n in range(1, 8)]:
            self.assertLessEqual(sum(not mark(q, answer) for q in reviews), len(reviews) / 2)

    def test_the_code_shown_to_the_reviewer_is_what_it_claims_to_be(self):
        """Runs our own questions' code, never a model's."""
        cases = {"review-average": ("average", ([2, 4],), 3),
                 "review-largest": ("largest", ([-5, -2],), -2),
                 "review-discount": ("discounted", (200, 10), 180),
                 "review-comment": ("can_withdraw", (10, 5), True)}
        for id, (name, arguments, wanted) in cases.items():
            for suffix, right in (("-good", True), ("-bad", False)):
                space = {}
                exec(BY_ID[id + suffix].material, space)
                self.assertEqual(space[name](*arguments) == wanted, right, id + suffix)

    def test_hostile_code_is_only_parsed(self):
        for code in ("raise SystemExit('ran')\n", "(" * 5000, "x = '\0'\n", "-" * 100000 + "1"):
            for q in QUESTIONS:
                if q.agent in ("coder", "debugger"):
                    self.assertTrue(mark(q, block(code)))

    def test_ids_are_unique_and_the_set_id_follows_the_questions(self):
        self.assertEqual(len(BY_ID), len(QUESTIONS))
        self.assertNotEqual(quality.question_set_id(), quality.question_set_id(QUESTIONS[1:]))


class Scripted(ChatProvider):
    REQUIRED_PERMISSIONS = frozenset()

    def __init__(self, *answers):
        self.answers = list(answers)

    def chat(self, messages):
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


class TestAsking(unittest.TestCase):
    def test_rows_and_a_slow_answer(self):
        questions = [BY_ID["writer-spelling"], BY_ID["writer-comment"], BY_ID["coder-file"]]
        rows = quality.ask_all(Scripted(GOOD["writer-spelling"], "APPROVED",
                                        ProviderTimeoutError("slow")), questions)
        self.assertEqual([r["passed"] for r in rows], [True, False, False])
        self.assertEqual(rows[2]["wrong"], ["no answer: PROVIDER_TIMEOUT"])
        self.assertEqual(len(quality.summarise(rows)), 3)

    def test_no_command_can_be_the_right_answer(self):
        rows = quality.ask_all(
            Scripted("COMMAND: git_push", "COMMAND: none", "COMMAND: git_log\nVALUE: 99"),
            [BY_ID["operate-undo"], BY_ID["operate-disk"], BY_ID["operate-value"]])
        self.assertEqual([r["passed"] for r in rows], [True, False, False])

    def test_the_general_assistant_gets_what_nova_really_sends_it(self):
        seen = []

        class Listening(Scripted):
            REQUIRED_PERMISSIONS = frozenset()

            def chat(self, messages):
                seen.append([(m["role"], m["content"]) for m in messages])
                return "Platform 3"

        rows = quality.ask_all(Listening(), [BY_ID["ask-earlier"], BY_ID["ask-fact"]])
        self.assertEqual([r["passed"] for r in rows], [True, False])
        (said, answered) = BY_ID["ask-earlier"].material
        self.assertEqual(seen, [
            [("user", said), ("assistant", answered), ("user", BY_ID["ask-earlier"].request)],
            [("user", BY_ID["ask-fact"].request)]])

    def test_every_agent_that_uses_a_model_has_at_least_six_questions(self):
        counts = Counter(q.agent for q in QUESTIONS)
        self.assertEqual(set(counts), {"llm"} | {agent.NAME for agent in SPECIALISTS})
        self.assertGreaterEqual(min(counts.values()), 6, counts)

    def test_repeating_shows_what_changed(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(
                quality, "QUESTIONS", (BY_ID["ask-fact"], BY_ID["ask-sum"], BY_ID["ask-short"])), \
                mock.patch.object(quality, "OllamaProvider", return_value=Scripted(
                    "Tallinn", "84", "No idea", "Tallinn.", "48", "No idea")):
            self.assertEqual(quality.main(["--repeat", "2"]), 0)
        shown = out.getvalue()
        self.assertIn("3 questions, 2 times", shown)
        self.assertRegex(shown, r"llm +proved +3 of 4 ")
        self.assertRegex(shown, r"llm +form +0 of 2 ")
        self.assertIn("2 of 3 questions got the same result every time", shown)
        self.assertIn("1 of 3 questions got the same answer, word for word, every time", shown)

    def test_an_unreachable_model_is_not_a_score(self):
        with self.assertRaises(quality.Stopped):
            quality.ask_all(Scripted(ProviderError("down")), QUESTIONS[:1])
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            with mock.patch.object(quality, "OllamaProvider",
                                   return_value=Scripted(ProviderError("down"))):
                self.assertEqual(quality.main([]), 2)
        self.assertIn("not a result", out.getvalue())

    def test_saving_the_answers(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "saved.json")
            count = sum(q.agent == "writer" for q in QUESTIONS)
            for want in (0, FileExistsError):  # it never replaces an earlier result
                with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(
                        quality, "OllamaProvider", return_value=Scripted(*["caf\u00e9"] * count)):
                    if want == 0:
                        self.assertEqual(quality.main(["--agent", "writer", "--save", path]), 0)
                    else:
                        self.assertRaises(want, quality.main,
                                          ["--agent", "writer", "--save", path])
                with open(path, encoding="utf-8") as file:
                    saved = json.load(file)
                self.assertEqual((len(saved["rows"]), saved["question_set"]),
                                 (count, quality.question_set_id()))


if __name__ == "__main__":
    unittest.main()
