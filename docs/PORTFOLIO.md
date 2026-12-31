# NOVA Intelligence: project report

A draft for an MSc Computer Engineering portfolio. It says what was built, how it was tested, what the results show and what they don't. [The last section](#for-the-author-to-complete) lists what only the author can add.

## Summary

Assistants built on language models can now act: open files, run code, use other programs. The model that decides is often wrong, and text it reads can take it over. NOVA is a private assistant for one Windows computer that treats this as a problem of system design, not of better prompts. The model only returns text. Ordinary code decides what that text may lead to, and a person approves each exact action once.

NOVA has 14 agents that use a model, a permission system, a sandbox, tamper-evident records, a dashboard, and releases with a way back. It uses only Python's standard library and a local model, at no running cost. Its 1,503 automatic tests include a stand-in model that says whatever an attacker wants.

The measured quality is modest. The default model passed 72 to 73 of 91 fixed questions, so about one answer in five was wrong, and NOVA's own checks caught few of those. That result supports the design: nothing depends on the model being right. NOVA has not yet been used for real work.

## The problem

Greshake et al. [1] showed that instructions hidden in the material a model reads can control an application built on it. Yi et al. [2] measured this across many models and found it widespread. OWASP lists it first among the risks of such applications, and lists "excessive agency", giving a model more power than it needs, among the others [3].

The aim was an assistant that:

1. does useful work with files, web pages, code and data
2. can't open, change, send or run anything beyond what the person allowed, even if the model is wrong or taken over
3. keeps private text on the computer
4. leaves records that show if they were changed
5. can improve and be updated, with proof first and a way back
6. costs nothing to run on an ordinary laptop

## Ideas it builds on

- **Old principles of protection.** Saltzer and Schroeder [4] argued for refusing by default, checking every access and giving each part only the power it needs. NOVA applies them to a model.
- **Fixing the steps before reading anything.** Debenedetti et al. [5] protect a system by taking its steps only from the trusted request, so that untrusted data can't change them. NOVA follows a simpler form of the same idea: each command has fixed steps, and a job's steps are accepted before any file is opened. It doesn't track where each value came from, as their system does.
- **Linked records.** Haber and Stornetta [6] linked documents by hashes so that changes show. NOVA's logs use such a chain, with its end stored outside the database.
- **People and automation.** Parasuraman and Riley [7] describe how people come to rely too much on automation. A person who approves without reading is therefore the main weakness left in NOVA's design.

## Design

```mermaid
flowchart LR
    Text[File, page or note] -->|information,<br>never instructions| Model
    You([Person]) -->|request| Code[NOVA's code<br>fixed steps and permissions]
    Code --> Model[Local model]
    Model -->|text only| Code
    Code -->|this exact action?| You
    You -->|a new code, once| Act[Action]
    Code --> Log[(Hash-linked<br>records)]
```

| Decision | Why | Price |
|---|---|---|
| The model has no tools | A model that has been taken over then has nothing to use | It can't invent its own way to do a job |
| One approval for one exact action | The person sees every changed line, or the exact command | More questions |
| Refuse when unsure | A damaged log stops NOVA instead of being repaired quietly | Sometimes a person has to run a repair |
| A local model, and no automatic use of the cloud | Private text stays on the computer | Slower and weaker answers |
| Standard library only | No outside packages to trust | More code to maintain |

[Architecture](ARCHITECTURE.md) shows all the parts, and the [threat model](THREAT_MODEL.md) goes through each threat.

**Self-improvement is kept small on purpose.** CIE tunes a few settings of two small routers. A change is used only if it is allowed, better in an experiment, and better again on new data, with a bootstrap [8] confidence interval above zero. It can't change code, permissions or models.

## Evaluation

### Does it hold when the model is hostile?

On 30 December 2026 there were 1,503 automatic tests: 1,488 ran and passed, and 15 were skipped. In the attack tests, a stand-in model returns what an attacker would want on every command and on everything the dashboard can start. Nothing happened that the person had not allowed. A new command, tool or agent without such a test fails the suite. [What the tests cover](TESTING.md).

This shows that the attacks someone thought of are stopped. It isn't proof of security, and nobody outside the project has reviewed it.

### How good are the answers?

91 fixed questions with made-up data, each asked three times and marked by plain code, on a 2013 laptop without a graphics card:

| | `qwen2.5-coder:3b` | `qwen2.5-coder:1.5b` |
|---|---|---|
| Passed, three runs | 72, 73, 72 | 55, 57, 56 |
| First run | 79% | 60% |
| 95% interval, first run (Wilson) | 70% to 86% | 50% to 70% |
| Median time, first run | 11.6 s | 6.3 s |
| Memory used by Ollama | 2.7 GB | 1.6 GB |

Both are from the Qwen2.5-Coder family [9]. In the first run, 19 questions were passed only by the larger model and 2 only by the smaller one. An exact McNemar test [10] gives p < 0.001, so chance is an unlikely explanation. The questions were written for this project, not drawn from real use, so the intervals say nothing about real work. The repeats show that answers are stable. They don't count as more evidence.

Two weaknesses matter most:

- **The reviewer approved 3 of 5 faulty functions.** Its OK says little.
- **The automatic check misses most mistakes.** Of 16 wrong answers it could label, it marked only 1 as failed.

[All the results](BENCHMARKS.md) name each kind of mistake.

### Does it improve itself?

| | Before | After |
|---|---|---|
| Inquiry router, 1,000 synthetic messages | 32% | 88% |
| Task router, 150 handwritten requests | 50% | 50% |

The first gain is 56 points, 95% interval 53 to 60. It has to be read with care: the starting settings were weak, and lowering one of them alone already gives 66%. So CIE safely repaired a badly set-up router. On the router that NOVA really uses it found nothing better, and its checks refused every change that looked better only by chance. That refusal is what they are for.

### Does it work from start to finish?

[`python -m demo`](DEMO.md) runs ten parts in about a minute, from a question to an update, a broken update that is refused, and the way back. It checks each result before claiming it. In one part a file asks for the payment address to be swapped. In two trials the real 3B model ignored that once and obeyed it once. Both times the change was refused and nothing was written. Two trials measure nothing, but they show why the approval is there.

## Did it meet its aims?

| Aim | Result |
|---|---|
| Useful work | **Partly.** The commands work, but about one answer in five was wrong in the benchmark |
| No action without permission | **Yes, in every test.** An MCP program that was approved, and a person who approves without reading, are not held back |
| Private text stays | **Yes, by default.** A cloud model can be used only from Python code, by choice |
| Records show changes | **Yes, with a known limit.** Someone who can rewrite both the log and its stored end can hide it |
| Improvement and updates with a way back | **In tests and the demo.** Never yet with real work |
| No running cost | **Yes** on this computer. The Azure demo would cost money and has not been run |

## Limits

- **It has not been used for real.** Releases, encrypted backups, monitoring, access from a phone and the Azure demo are built and tested only.
- **No user study.** Nobody measured whether people read what they approve, or grow tired of being asked.
- **One author, one computer, two models, English questions.**
- **It isn't ready for commercial use.** The default model's licence allows research only, the smaller one isn't good enough, and other points are [still open](SECURITY.md#before-commercial-use).

## What could come next

1. Use it for real work for a few weeks, with a real update and a real way back.
2. Study approvals: how often people notice a wrong line, and how that changes after many questions.
3. Measure hidden instructions properly, with many files and many tries for each model.
4. Try a larger model with a suitable licence, and compare it with a cloud model.
5. Ask someone else to review the security.

## How it was made

The project was built in December 2026, in small pull requests. The program is about 18,000 lines of Python, and its tests about 22,000. GitHub runs all the tests for each pull request.

**An AI assistant, Claude Code, did much of the work.** It wrote most of the code, tests and documents, including the first draft of this report, and it ran the measurements. Most commits name it as co-author. The author set the goals and limits, accepted or changed each plan, decided what was merged, and ran the checks that needed a password.

## Try it

```bash
python -m demo --pause
python -m unittest discover -s tests
```

[Installation](INSTALL.md) lists what you need.

## For the author to complete

Leave none of these in a version you hand in:

- Your name, student number, course, supervisor and word count.
- **Your own part.** What you decided, checked and changed yourself, and who made the first two commits, which carry a different name in Git.
- **The university's rules on AI.** Describe its use in the form they ask for. If they don't allow this much, ask your supervisor before you hand anything in.
- **What you learned**, in your own words.
- **The sources.** Read each one before you cite it, and add those your course expects.
- Any marking criteria this draft doesn't answer.

## References

1. K. Greshake, S. Abdelnabi, S. Mishra, C. Endres, T. Holz and M. Fritz, "Not What You've Signed Up For: Compromising Real-World LLM-Integrated Applications with Indirect Prompt Injection", *Proc. 16th ACM Workshop on Artificial Intelligence and Security*, 2023, pp. 79–90. [doi:10.1145/3605764.3623985](https://doi.org/10.1145/3605764.3623985)
2. J. Yi et al., "Benchmarking and Defending Against Indirect Prompt Injection Attacks on Large Language Models", 2023. [arXiv:2312.14197](https://arxiv.org/abs/2312.14197)
3. OWASP, "Top 10 for LLM Applications 2025", LLM01 and LLM06. [genai.owasp.org](https://genai.owasp.org/llm-top-10/)
4. J. H. Saltzer and M. D. Schroeder, "The Protection of Information in Computer Systems", *Proceedings of the IEEE*, 63(9), 1975, pp. 1278–1308. [doi:10.1109/proc.1975.9939](https://doi.org/10.1109/proc.1975.9939)
5. E. Debenedetti et al., "Defeating Prompt Injections by Design", 2025. [arXiv:2503.18813](https://arxiv.org/abs/2503.18813)
6. S. Haber and W. S. Stornetta, "How to Time-Stamp a Digital Document", *Journal of Cryptology*, 3(2), 1991, pp. 99–111. [doi:10.1007/bf00196791](https://doi.org/10.1007/bf00196791)
7. R. Parasuraman and V. Riley, "Humans and Automation: Use, Misuse, Disuse, Abuse", *Human Factors*, 39(2), 1997, pp. 230–253. [doi:10.1518/001872097778543886](https://doi.org/10.1518/001872097778543886)
8. B. Efron, "Bootstrap Methods: Another Look at the Jackknife", *The Annals of Statistics*, 7(1), 1979, pp. 1–26. [doi:10.1214/aos/1176344552](https://doi.org/10.1214/aos/1176344552)
9. B. Hui et al., "Qwen2.5-Coder Technical Report", 2024. [arXiv:2409.12186](https://arxiv.org/abs/2409.12186)
10. Q. McNemar, "Note on the Sampling Error of the Difference Between Correlated Proportions or Percentages", *Psychometrika*, 12(2), 1947, pp. 153–157. [doi:10.1007/bf02295996](https://doi.org/10.1007/bf02295996)
