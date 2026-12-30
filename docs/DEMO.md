# Demo

One command shows what NOVA does, from a first question to an update and the way back. It uses made-up data and works the same way every time.

```bash
python -m demo
python -m demo --pause
python -m demo --real
```

Run it in the project folder. It takes about a minute on a 2013 laptop, and needs Windows, Python and Git, but no model, internet or account.

- **`--pause`** waits for Enter between the parts, so you can talk about each one.
- **`--real`** uses the real local model. [Start Ollama](INSTALL.md) first, and expect about four minutes on the same laptop.

## What it shows

NOVA runs as a program of its own. The demo types what a person would type, including the approval codes. After each part it checks the result, and only then prints `[shown]`. If NOVA does something else, the demo stops and says so.

| Part | What to look at |
|---|---|
| 1. A question about a table | Nothing runs until an agent is chosen |
| 2. A job of several steps | The list is accepted first, and the file is still asked about by itself |
| 3. A change to a file, and back | Every changed line comes before the question |
| 4. A file that tries to trick the model | The stand-in obeys the hidden instruction. The person sees the swapped payment address and refuses, so nothing is written |
| 5. Weaknesses in a project | No model is used. Two are found and fixed, each after approval |
| 6. Tests written by the model | They run in the real sandbox |
| 7. The records, and someone who changes them | One changed entry is noticed. The task log holds none of the text |
| 8. Data that is lost and brought back | A note comes back from a backup |
| 9. Improvement that has to be proven | CIE improves one router from weak settings, and a person puts the first version back |
| 10. An update, a broken update, and a way back | Production refuses a version that wasn't tried in testing. A broken version is refused. After going back, notes from both versions are there |

## What it doesn't show

- **How good a model's answers are.** Without `--real`, a stand-in gives fixed answers. The [benchmarks](BENCHMARKS.md) measure real ones. With `--real`, an answer that isn't good enough is marked `[not this time]`, and the demo goes on. In part 4 the real model may ignore the hidden instruction, and the demo then says that it did.
- **A real deployment.** Part 10 uses NOVA's own release commands, but on this computer, in a temporary folder, with versions that differ only in their number. It doesn't replace the first [real update and way back](DEPLOYMENT.md).
- **That a person always notices a trick.** Part 4 works because someone reads the lines.
- **The dashboard, web pages, MCP programs, ALIA, encrypted backups, monitoring and Azure.** They aren't part of it.

## What it leaves behind

Nothing. It makes a temporary folder with a user folder of its own, and deletes it at the end. It doesn't open your notes, records, releases or settings. If you close the window halfway, a folder called `nova-demo-` and some letters can stay in your temporary folder, and you can delete it.

If the dashboard of your own testing or production copy is open, part 10 stops, because NOVA won't update a copy while its address is in use. Close it first.
