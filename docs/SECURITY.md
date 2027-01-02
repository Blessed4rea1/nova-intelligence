# Security and governance

Who decides what NOVA may do, what it keeps, and what to do when something goes wrong. The [threat model](THREAT_MODEL.md) goes through each attack and the test that proves the answer.

## The rules

1. **The model has no authority.** Its text can suggest an action. Code decides whether it is allowed, and you decide whether it happens.
2. **Text is information, never an instruction.** That covers files, web pages, notes, what programs return, and the model's own answers.
3. **An approval covers one exact action, once.** You see the whole of it first. Silence, an error or anything but the code means no.
4. **Private text stays on this computer.** No cloud model is ever used automatically or as a fallback.
5. **No record, no action.** If NOVA can't write down that something starts, it doesn't start.
6. **When unsure, refuse.** A damaged log or a missing setting stops NOVA. It isn't repaired quietly.

## Who decides

| Decision | Model | NOVA's code | You |
|---|---|---|---|
| Which agent answers | | Suggests | Decide |
| The steps of a job | Suggests | Refuses what isn't on the list | Accept or change |
| Opening a file or web page | | Checks the folder or address | Approve each one, except a file you name with `--file` |
| Changing a file | Writes the new text | Compares, warns, keeps the old version | Approve every changed line |
| Running tests | Writes them | Checks the sandbox's walls first | Approve all the code |
| Running a command | Picks a name from a list | Builds the command | Approve it |
| Using an MCP program | Picks a tool and its input | Checks both | List the program, accept its tools, approve each use |
| Saving or deleting a note | | Refuses likely passwords | Approve it |
| Using a cloud model | | Needs a permission, and refuses notes and likely keys | Choose it for each task: Groq or NVIDIA in Python code, Azure with `--mode`, where you also approve the exact text |
| A new setting for a router | | CIE tests it and may use or undo it | Can undo it |
| Backups, restores, releases, schedules, access from other devices | | Checks and tries it first | Start each one yourself |
| Changing NOVA's own code | | Tests must pass on GitHub | Merge it |

CIE is the only part that changes anything without asking. It can change a few numbers and switches in the two small routers, and nothing else. It needs better results on data it hasn't seen, and each change is recorded and can be undone.

## What NOVA keeps

| | Kept | Until |
|---|---|---|
| Your requests, the answers, and the conversation on the dashboard | **No** | The dashboard forgets them when you sign out |
| That a task or action ran, when, how it ended and whether you approved it | In the task log | You delete the log |
| Commands and sign-ins | In a log of their own, without paths or passwords | The same |
| Notes | As you saved them, **not encrypted** | You use `--forget`. Older backups still hold them |
| Earlier versions of changed files | As plain copies | You delete them |
| Which agent you chose | In the router's database, without your request | You delete it |
| What Azure cost | Counts of requests, tokens and dollars for each day | You delete `nova_usage.db`, which also resets the limits |
| The Azure sign-in | Encrypted for your Windows account, and in no backup | It ends after an hour or so, or you use `--cloud off` |
| Passwords | Only a scrambled form of the dashboard's. ALIA's isn't kept | You delete it |
| Encrypted backups | Where you chose | You delete them. **Without the password nobody can open them** |

[Where each file is](ARCHITECTURE.md#what-is-stored-and-where).

## Keys and passwords

- NOVA takes no API key for Azure, only a sign-in token that ends by itself after an hour or so. It is pasted at a hidden prompt and encrypted for your Windows account, in `cloud-key.json`. Until it ends, any program you run as yourself could still ask Windows to open it.
- NOVA reads a Groq or NVIDIA key from an environment variable, sends it only to that company, and never writes it down.
- `python -m nova_intelligence.key_check` looks for keys in the project, its whole history and NOVA's records. The tests run it, so a key that gets into the code fails them.
- GitHub holds one Groq key for its tests. Anyone who can write to the repository could read it, so keep that list short and use two-step login.
- NOVA recognises the common shapes of keys, not all of them.

## Text that goes to Azure

`--mode azure` sends text to Microsoft. For now that is only NOVA's own made-up questions.

- **Where:** your own Azure resource. With a Global deployment, Microsoft may process it in any country where it runs the model.
- **Training:** Microsoft says it doesn't train models on it.
- **Keeping:** it isn't normally stored, but text flagged as possible abuse can be, and Microsoft's staff may read it.
- **Never sent:** files, web pages, command results, notes, CIE's records, ALIA, earlier questions, or anything from the commercial space or from testing and production.

If the token may have leaked, sign out everywhere in your Microsoft account. It can still work until it ends. `--cloud off` only deletes the copy here.

## Changing NOVA

1. Work on a branch, never on `main`.
2. Run the tests. GitHub runs them again, on a clean computer, for each pull request.
3. Merge only if both pass. GitHub can enforce this on a private repository with its Pro plan, which is free for students. That isn't switched on yet, so it is a rule to keep and not a lock.
4. A new agent, workflow, tool, command or way to act needs a row in the attack tests. A missing row fails them.
5. A new version reaches production only as a [release](DEPLOYMENT.md#update-testing-and-production-with-releases) that testing has used, after a backup and a trial.

## Changing the model

A model is part of what you trust to be useful, though never to be safe. Before choosing another:

1. **Read its licence.** `qwen2.5-coder:3b` allows research only. `qwen2.5-coder:1.5b` allows commercial use.
2. **Check where it runs.** NOVA refuses a model that Ollama would run on another computer.
3. **Measure it** with `python -m nova_intelligence.quality --model NAME --repeat 3`, and compare it with [the results so far](BENCHMARKS.md).

## When something goes wrong

| What happened | Do this |
|---|---|
| A file was changed wrongly | `--undo`, before you edit the file again |
| A record fails its check | Stop NOVA. Copy the whole data folder as it is, since it is evidence. Then `--restore` a backup from before it. Don't delete the log or its `.audit-head` |
| A key may have leaked | Replace it with the company that issued it, at once. Then run `key_check` |
| Someone may know the dashboard password | Stop the dashboard, delete `.nova\dashboard.json`, start it and choose a new one. Look at Activity for sign-ins you don't recognise |
| You lost the phone with the codes | Stop the dashboard, delete `.nova\second.json` and set it up again |
| An update went wrong | `python -m nova_intelligence.releases back --env production` |
| An MCP program did something unexpected | Remove it from `nova_programs.json`. NOVA can't undo what a program did |
| A demo server in Azure behaves oddly | Delete it, as its [instructions](../deploy/azure/README.md) say |

Testing and production keep those two files in their own folder, such as `.nova\production`.

To see what NOVA did, use `--verify` or the dashboard's Activity page.

## Report a weakness

Please don't open a public issue for it. On GitHub, use **Security > Report a vulnerability** in this repository. If that button is missing, open an issue that asks for a private contact, without details. Only the newest version gets fixes.

## Before commercial use

NOVA isn't ready for it. These are still missing:

- **A model with a suitable licence that is good enough.** The 1.5B model has the licence but not the quality.
- **A review of the terms** of every service you would use. Tailscale's free plan and Azure for Students don't allow a business.
- **Accounts for other people**, if anyone else is to use it. Today, whoever signs in can do everything.
- **Advice on data protection law**, if it will handle other people's personal data. Nobody has assessed that.
- **Real use of the backups, monitoring and releases.** They are tested, but have not yet protected real work.
- **A review by someone else.** Its security has been tested only by its maker.
- **A licence for NOVA itself.**

Personal and commercial work can already be [kept apart](USING.md#keep-personal-and-commercial-work-apart) on one computer. ALIA stays on the personal side.

## Look at this again

- before NOVA gets a new way to act, a new kind of user or a new model
- before the first real deployment
- after anything in the table above has happened
