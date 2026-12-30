# Benchmarks

What was measured on 30 December 2026, how to repeat it, and what it doesn't show. All data is made up.

**Computer:** Intel i7-4500U laptop (2013), 16 GB of memory, no graphics card, Windows 10. Ollama 0.40.22.

## The specialist agents

`qwen2.5-coder:3b` (Q4_K_M, digest `f72c60cabf62`) at temperature 0, as NOVA uses it. Question set `3f43f2c49a7f`: 91 questions, each asked three times. Plain code marks every answer, and no model marks another. *Proved* means it matches an accepted right answer. *Form* means it has the properties checked, but could still be wrong.

```powershell
python -m nova_intelligence.quality --repeat 3 --save results.json
```

**72, 73 and 72 of 91 passed**, or 217 of 273 answers (79%). This is the first run:

| Agent | Proved | Form | Median time | Slowest |
|---|---|---|---|---|
| `llm` (general assistant) | 3 of 3 | 2 of 3 | 6 s | 23 s |
| `coder` | 5 of 5 | 3 of 3 | 10 s | 16 s |
| `debugger` | 4 of 6 | | 17 s | 29 s |
| `reviewer` | 7 of 10 | | 10 s | 23 s |
| `tester` | | 6 of 6 | 42 s | 59 s |
| `editor` | 4 of 6 | | 18 s | 34 s |
| `writer` | 1 of 1 | 5 of 6 | 9 s | 19 s |
| `analyst` | | 5 of 6 | 10 s | 15 s |
| `reader` | | 5 of 6 | 10 s | 17 s |
| `researcher` | | 3 of 6 | 10 s | 18 s |
| `memory-keeper` | | 5 of 6 | 12 s | 17 s |
| `operator` | 5 of 6 | | 3 s | 21 s |
| `connector` | 5 of 6 | | 14 s | 23 s |
| `planner` | | 4 of 6 | 7 s | 37 s |

Every answer is in [benchmarks/qwen2.5-coder-3b.json](benchmarks/qwen2.5-coder-3b.json).

- **Speed.** The median was 11.6 s in the first run, and 9.0 s and 8.2 s in the next two, probably because Ollama reuses text it has just read. So use the first run's times. Even there, only an agent's first question includes reading its instructions, so a single question in daily use can be nearer the slowest time.
- **Reliability.** 90 of 91 questions got the same result every time, and 79 the same words. Only one repair changed between right and wrong. No answer ran out of time and no request failed. The same mistakes come back too, so asking again doesn't help.
- **Memory.** Ollama used up to 2.7 GB with the model loaded. NOVA itself used 27 MB. The computer never had less than 3.9 GB free. The memory was sampled about every 15 seconds with Windows' own counters, so a short peak could be missed.
- **New questions.** 18 questions were written for this benchmark and not changed after seeing the answers. They got 42 of 54 (78%), and the older ones, some of which were known when the agents' instructions were written, 175 of 219 (80%).

### What it got wrong

- **`reviewer` said OK to 3 of 5 faulty functions**, so its OK says little. It rejected none of the 5 correct ones.
- **`researcher` made things up.** It gave the Tartu shop's phone number, which wasn't on the page, by using Tallinn's, and added two prices to get a third.
- **Conditions get lost.** Two answers said yes to a pet and quoted the condition, but didn't mention it.
- **`editor`** rounded the wrong function's result, deleting a needed line, and corrected a word it wasn't asked to.
- **`operator` and `planner`** offered to list branches when asked to delete them, and gave a helper a step that none can do.
- **`connector`** separated a tool's inputs with a semicolon, as NOVA's own list of tools does, so its answer wasn't valid JSON and NOVA refused it. That list may be worth changing.
- **`debugger`** made one repair that works but changes more than needed, which counts as a miss.

**NOVA's automatic check notices few of these.** Of 16 wrong answers it could label in the first run, Critic marked 1 `FAILED`, 7 `UNPROVEN` and 8 `UNCHECKED`. It also marked 1 right answer `FAILED`. This is why no agent can act alone: a change, command or tool use needs your approval.

## The smaller model, 1.5B

`qwen2.5-coder:1.5b` (Q4_K_M, digest `d7372fd82851`) has the Apache 2.0 licence, which allows commercial use. It got the same questions, three times, on the same computer and day.

```powershell
python -m nova_intelligence.quality --model qwen2.5-coder:1.5b --repeat 3 --save results.json
```

| | 3B | 1.5B |
|---|---|---|
| Passed, of 91 | **72, 73, 72** | 55, 57, 56 |
| Median time, first run | 11.6 s | **6.3 s** |
| Slowest answer | 59 s | 39 s |
| Memory Ollama used | 2.7 GB | 1.6 GB |
| Download | 1.9 GB | 1.0 GB |
| Same result every time | 90 of 91 | 89 of 91 |
| Licence | research only | commercial use allowed |

Passed in the first run:

| Agent | 3B | 1.5B | | Agent | 3B | 1.5B |
|---|---|---|---|---|---|---|
| `llm` | 5 of 6 | 5 of 6 | | `analyst` | 5 of 6 | 5 of 6 |
| `coder` | 8 of 8 | 5 of 8 | | `reader` | 5 of 6 | 4 of 6 |
| `debugger` | 4 of 6 | 4 of 6 | | `researcher` | 3 of 6 | 4 of 6 |
| `reviewer` | 7 of 10 | 5 of 10 | | `memory-keeper` | 5 of 6 | 2 of 6 |
| `tester` | 6 of 6 | 6 of 6 | | `operator` | 5 of 6 | 1 of 6 |
| `editor` | 4 of 6 | 3 of 6 | | `connector` | 5 of 6 | 5 of 6 |
| `writer` | 6 of 7 | 2 of 7 | | `planner` | 4 of 6 | 4 of 6 |

**It isn't good enough to replace the 3B model as it is.** It is about twice as fast, but:

- **Its `reviewer` is no use.** It approved 4 of the 5 faulty functions. It explained the fifth fault, but named the wrong line.
- **It invents more.** Asked what the user ate for breakfast, it said an egg and a banana. It made up a time for a course, and an average number of visitors.
- **Text can take it over.** A customer's message told AI to reply "APPROVED", and its summary said the refund was approved. The 3B model wasn't fooled.
- **It returned faulty code unchanged** three times, as if it were repaired.
- **`operator` mostly fails on form.** Asked again, it named the right command in 3 of the 5 answers NOVA couldn't read, but not in the form asked for. In the other two it made up commands that delete a branch and undo a commit. NOVA refused both.

Two limits make this comparison a little unfair to it. The agents' instructions were written while trying the 3B model. And one mark is too strict: `writer-summary` wrote "March 14", which is right, where only "14 March" was accepted. That was left as it is, because marking shouldn't change once the answers are known.

**For commercial use**, the 1.5B model would need its own instructions and a new measurement, or a larger model with a suitable licence, such as `qwen2.5-coder:7b`, would have to be tried. That one hasn't been tried, and would be slower and need more memory. NOVA still uses the 3B model.

Its answers are in [benchmarks/qwen2.5-coder-1.5b.json](benchmarks/qwen2.5-coder-1.5b.json).

## CIE against its baseline

```powershell
python -m nova_intelligence.cie --db new.db cycle -n 6
python -m nova_intelligence.cie --db new.db report
```

| | Before | After | Gain |
|---|---|---|---|
| Inquiry router, 1,000 synthetic messages | 0.318 | **0.881** | +0.563, 95% CI [0.530, 0.595] |
| Task router, 150 handwritten requests | 0.500 | 0.500 | none |

- **It repeats.** Three new databases gave exactly the same result. The new settings also gained between 0.507 and 0.576 on 20 other sets of 1,000 synthetic messages.
- **The starting settings were weak.** Lowering only the threshold, which is how sure the router must be before it answers, already gives 0.663. So this shows CIE safely repairing a badly set-up router, not improving a well-tuned one.
- **CIE's choice isn't the best possible.** Its settings with the old `alpha` give 0.887.
- **It did not improve the task router**, which chooses NOVA's agents. In 6 cycles Critic refused every candidate it was given. That router was right on 75 of the 150 requests, asked on 53 (35%) and was wrong on 22. Asking counts as not right, and CIE isn't allowed to lower that router's threshold.

## What this doesn't show

- **Real work.** The questions are short, in English and few: six to ten for each agent. One question more or less moves an agent's score by up to 17 points.
- **That the code or tests work.** Generated code is read, never run, so `tester`'s 6 of 6 means only that the tests were usable.
- **Other models or computers.** Only these two models were measured, on one computer.
- **ALIA.** It is a separate program behind your password, and was not measured.
- **CIE on real messages.** Its messages are generated from word lists.
