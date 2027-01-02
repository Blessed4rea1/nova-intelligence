# NOVA Intelligence

NOVA is a private AI assistant that runs on your own Windows computer. It answers questions, works with files, web pages and code, and does small jobs of several steps. A language model suggests. NOVA's own code checks, and **you approve anything that changes, sends or runs something.**

It uses a local model through [Ollama](https://ollama.com), so your text stays on your computer unless you choose otherwise. It is written in Python's standard library alone, and costs nothing to run.

```mermaid
flowchart LR
    You([You]) -->|command or dashboard| NOVA
    subgraph PC[Your computer]
        NOVA[NOVA<br>rules, permissions, records]
        NOVA <-->|asks, gets a suggestion| Model[Local model<br>in Ollama]
        NOVA -->|only after your code| Act[Files, web page,<br>commands, programs]
        NOVA --> Log[(Tamper-evident<br>records)]
    end
```

![NOVA's dashboard asks for approval. A file told the model to swap a payment address, and both changed lines are shown above the code to type.](docs/images/approval.png)

*A made-up invoice tells the model to swap the payment address, and here the model obeys. You see the changed line before anything is written.*

## See it in a minute

```powershell
python -m demo
```

Ten parts with made-up data, from a first question to an update and the way back. It needs Windows, Python and Git, but no model or account, and it leaves nothing behind. [What it shows](docs/DEMO.md).

## Start

You need Windows 10 or 11, Python 3.9 or later, Git and Ollama. [Installation](docs/INSTALL.md) has every step.

```powershell
ollama pull qwen2.5-coder:3b
python -m nova_intelligence --status
python -m nova_intelligence "Which month had the highest sales?" --file sales.csv
python -m nova_intelligence --dashboard
```

NOVA shows which agent it would use and waits. Nothing runs until you type `y`.

## What it can do

| | Command | Asks you first |
|---|---|---|
| Answer questions, write, code and work with data | `"your request"` | Which agent to use |
| Answer from a document or web page | `--read`, `--web` | Before opening it |
| Change a file, and undo it | `--edit`, `--undo` | Shows every changed line |
| Write tests and run them in a sandbox | `--test` | Shows all the code |
| Look for weaknesses in a project | `--defend` | Before reading, and before each fix |
| Answer from Git or Windows | `--operate` | Shows the exact command |
| Remember, recall and forget | `--remember`, `--recall`, `--forget` | Before each save and delete |
| Use an MCP program | `--connect`, `--use` | Before each use |
| Do a job of up to five steps | `--do` | Before the job, and before each file or page |
| Do most of this in the browser | `--dashboard` | The same questions |

[Using NOVA](docs/USING.md) explains each one.

## What keeps it safe

- **The model never acts.** It returns text. NOVA's code decides what that text may lead to.
- **Each approval covers one exact action, once.** You type a new 4-digit code after seeing what will happen.
- **No automatic use of a cloud model.** NOVA uses a model on your computer unless a command says `--mode azure` or `--mode hybrid`, and then asks before each request. The dashboard can't.
- **Everything is recorded**, in logs that show if they were changed. Your messages and the answers are not in them.
- **Attacks are part of the tests.** A stand-in model says whatever an attacker wants, on every command.

[Security and governance](docs/SECURITY.md) says who decides what. The [threat model](docs/THREAT_MODEL.md) also lists what nothing here stops.

## It improves itself, within limits

CIE, Continuous Intelligence Evolution, tests small changes to NOVA's settings and keeps only those proven better on new data. It can't change code, permissions or models. On synthetic messages it raised one router from 32% to 88% right, starting from weak settings. It did not improve the router that chooses NOVA's agents. [How CIE works](docs/CIE.md).

## How well it works

Measured on a 2013 laptop without a graphics card, on 91 fixed questions:

| Model | Passed | Median time | Memory | Licence |
|---|---|---|---|---|
| `qwen2.5-coder:3b`, the default | 72 to 73 | 12 s | 2.7 GB | Research only |
| `qwen2.5-coder:1.5b` | 55 to 57 | 6 s | 1.6 GB | Commercial use allowed |

So about one answer in five was wrong, even with the better model. **Treat every answer as a draft.** [All results, and what they don't show](docs/BENCHMARKS.md).

## Where it stands

Version 0.1.1, for one person on one computer. It has no accounts for other people.

| | State |
|---|---|
| Everything in the table above | Works, and is tested on every change |
| ALIA, a separate personal assistant | Connects through a sandbox copy. Not on the dashboard yet |
| Releases, encrypted backups, monitoring, access from a phone | Built and tested. Not yet used for real |
| A demo server in Azure | Scripts tested against a stand-in. Never run in Azure |
| Azure | `--mode azure` is built but has only been tried with a stand-in, never with Azure itself. For now it sends only NOVA's own test questions |
| Other cloud models | Your own requests can go to Groq or NVIDIA from Python code only. NVIDIA has never been tried for real |
| Commercial use | **Not ready.** The default model's licence doesn't allow it. See [what is missing](docs/SECURITY.md#before-commercial-use) |

## Documents

| | |
|---|---|
| [Installation](docs/INSTALL.md) | Set it up, check it, update it, remove it |
| [Using NOVA](docs/USING.md) | Every command and the dashboard |
| [Project report](docs/PORTFOLIO.md) | The problem, the design, the results and their limits |
| [Demo](docs/DEMO.md) | What each part of it shows, and what it leaves out |
| [Architecture](docs/ARCHITECTURE.md) | The parts, with diagrams, and why it is built this way |
| [Deployment](docs/DEPLOYMENT.md) | Production, releases, backups, monitoring, other devices, Azure |
| [API and MCP](docs/API.md) | Python, the dashboard's requests, MCP programs, result codes |
| [Security and governance](docs/SECURITY.md) | Who decides, what is kept, what to do when something goes wrong |
| [Threat model](docs/THREAT_MODEL.md) | What could go wrong and which test proves the answer |
| [CIE](docs/CIE.md) and its [anchor protocol](docs/CIE_ANCHOR_PROTOCOL.md) | Self-improvement, and repairing its records |
| [ALIA](docs/ALIA_ADAPTER.md) | How the two connect |
| [Benchmarks](docs/BENCHMARKS.md) | Results and limits |
| [Tests](docs/TESTING.md) | What the tests cover |

```powershell
python -m unittest discover -s tests
```

The tests need no model, internet or account.

Copyright (c) 2026 Abdiqafar Mohamoud. You are welcome to read this code. There is no licence yet, so nobody else has permission to use, change or share it.
