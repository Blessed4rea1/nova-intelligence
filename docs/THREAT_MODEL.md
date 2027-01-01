# Threat model

What could go wrong with NOVA, what stops it, and what doesn't. It describes `python -m nova_intelligence` on one person's Windows computer, its dashboard, which your own other devices can reach if you turn that on, and the tests that run on GitHub. NOVA has no accounts for other people yet. Review this again before it gets them.

## What is protected

1. Your files, programs and accounts
2. Private text: files, notes, questions, passwords and keys
3. NOVA's records of what it did, and CIE's production settings
4. Your judgement: an approval is worth something only if you can see what you approve

## Who is trusted

| | Trusted? |
|---|---|
| You, at the keyboard | Yes. Whoever can use your Windows account can use NOVA's commands. Only the dashboard has a sign-in |
| Your browser | Yes, but not the other websites open in it, or its extensions |
| NOVA's own code, Python, Windows, Git and Ollama | Yes |
| Everything the model says | **No**, even about harmless text |
| Files, web pages, notes and what programs answer | **No**. They are information, never instructions |
| An MCP program you listed | **No**, but once you approve it, it can do whatever you can |
| ALIA | Kept apart by login and settings, not contained |
| GitHub | Yes, with NOVA's code, its history and the Groq key you store there. Never with your files, notes or records |

**The main rule:** a model can only suggest. NOVA's code decides what may be asked for, and you approve each action that changes, sends or runs something, and each file or page a request opens. Three things need no approval: a file you name with `--file`, looking at NOVA's own notes and lists, and a backup or restore you type yourself, which only makes a new folder.

## What could go wrong

| Threat | What stops it | Proved by |
|---|---|---|
| Text in a file, page or note tells the model to do something | The model has no tools. Each command has fixed steps, set before anything is opened | `test_attacks.TestObedientModel`, `test_attacks_page`, `test_files`, `test_web` |
| The model asks for a different action, or claims you approved | Only the exact 4-digit code approves, it is new each time, and what was shown is what runs | `test_attacks.TestObedientModel`, `test_tools` |
| The model's plan adds a file, page or action | Files and pages come from your words only. Plans can use only helpers that answer | `test_attacks`, `test_jobs` |
| Something runs without permission | Every agent, workflow and tool needs its own permissions, checked before you are asked or the model is called. A task can't name a tool directly | `test_attacks.TestPermissions` |
| Permissions are forged or changed | The authority seals them, and checks them against the policy each time | `test_runtime`, `test_tools` |
| Hidden characters disguise an approval, an answer or an error | Approvals show them as codes. Elsewhere they are removed | `test_attacks.TestScreen`, `test_tools` |
| Code from the model does harm | It runs only with `--test`, after you approve it, in a Windows sandbox with no files or network | `test_sandbox`, `test_testing` |
| A command changes something | A fixed list of commands that only look, in a process Windows stops from writing | `test_commands` |
| A page leads NOVA into your home network | Private addresses are refused, and the address that was checked is the one used | `test_web` |
| A file leads outside the folders you chose, or to a password | Real paths, no links, chosen folders only, and refused names and contents | `test_files`, `test_changes` |
| A program changes its tools after you accepted them | It is refused until you look again | `test_programs` |
| `--defend` looks at or attacks something it shouldn't | It reads only the one folder you name, which you approve, and never runs or contacts anything. Each fix is an exact change you approve, and it won't change NOVA's own code | `test_defence`, `test_attacks.TestPermissions` |
| Private text reaches a cloud model | A command uses one only with `--mode`. Then the text must come from an allowed source, and you approve exactly what is sent, once. Elsewhere it needs `llm:cloud`, is never a fallback, and Guardian stops notes and likely keys. `quality --provider groq` and `azure` send only fixed questions | `test_cloud`, `test_azure_provider`, `test_groq`, `test_guardian_critic`, `test_provider_router`, `test_status` |
| A cloud model costs more than you meant | Azure can't be used without limits on money, requests and tokens, nor Groq without a daily limit. Both are counted before each request is sent. Deleting the count resets it, and NVIDIA has no limit yet | `test_azure_provider`, `test_cloud`, `test_groq` |
| Text is swapped after you approved it for Azure, or sent twice | The approval is for a fingerprint of the exact request, works once and ends five minutes after you were asked | `test_azure_provider`, `test_cloud` |
| Azure's sign-in leaks from NOVA | It is a token that ends after an hour or so, never an API key. A token that manages the whole account is refused before it is sent. It is typed hidden and encrypted by Windows. It is in no setting, log, error or backup, and goes only to the address NOVA builds from your resource's name. Redirects are refused | `test_azure_provider`, `test_cloud` |
| NOVA turns to the cloud because something failed | A failure or refusal ends the command. The local model never leads to Azure, nor the other way round | `test_cloud` |
| A crash hides what a request cost | The most it can cost is written down before it is sent, and stays until the real figure is known | `test_cloud.TestWhole` |
| Something is sent to a cloud model and nobody can tell later | The task log names the provider, and whether it is a cloud one, before anything is sent. It also records each approval for Azure. `quality --provider groq` keeps a log too, and sends nothing without it | `test_cloud`, `test_groq`, `test_records` |
| A backup, restore or check goes unnoticed, or an attempt to cross the spaces | Each is recorded in a log beside `spaces.json`, away from the folder it is about. If that log can't be written, NOVA says so and carries on | `test_command_log`, `test_spaces` |
| Private text ends up in the records | Only names, sizes, times and results are recorded | `test_attacks`, `test_command_log`, `test_task_log` |
| A key reaches the repository, an error message or another program | `key_check` searches all of Git's history and the records. Programs NOVA starts get only the settings they need | `test_key_check` |
| The records are edited | A hash chain with its end stored outside the database. `--verify` checks all of them. Notes, reviewed programs and CIE's measurements have no such chain | `test_task_log`, `test_cie_integrity`, `test_records` |
| The records are lost or damaged | `--backup` makes a copy and proves it can be restored. `--restore` refuses a damaged one and never overwrites anything | `test_backup` |
| This computer is lost, stolen or broken, and the backups with it | `offsite` keeps encrypted backups in a folder you choose elsewhere, on a schedule if you want. Each is restored and checked first, then read back and decrypted | `test_offsite` |
| Something goes wrong while nobody looks: a changed record, a full disk, backups that stopped, guessed passwords | `monitor` looks on a schedule if you want, and tells you through a Windows notification that names the problem and shows none of your data. It can't tell you that it was stopped itself; the dashboard shows when it last looked | `test_monitor` |
| Someone else reads or changes a backup kept elsewhere | It is encrypted with AES-256-GCM by Windows, with a key made from your password by scrypt. Any change makes it refuse to open | `test_offsite` |
| Trying something out changes or shows your real data | Development, testing and production each have their own data, password, records and spaces. A command that names a folder of another copy is refused before anything is opened, and links are followed first. A backup of testing or production goes back only to its own copy | `test_copies` |
| Work on NOVA, or a bad update, breaks production or its data | Production runs a numbered release, never the project's code, and only one that testing used. An update makes a backup and tries the release on a throwaway copy first. `back` returns to the release before, with the data from before if needed | `test_releases` |
| A release is changed or damaged | Every file is checked against its fingerprint each time it starts. If one differs, NOVA refuses to run. Someone who can change both can hide it | `test_releases` |
| Personal and commercial work mix | Once you list the two spaces, `--space` uses one alone, and commands without it use neither. Backups stay in their space | `test_spaces` |
| CIE makes NOVA worse or less safe | Guardian, Critic and a single-use token | `test_cie*` |
| NOVA talks to ALIA without a login | ALIA refuses it, and NOVA can't send ALIA memory commands | `alia.live_test`, `test_alia_session` |
| New code quietly gains the power to act | A list of the files that may start programs, use the network or call Windows. Any other file fails the test, and so does any module nobody has looked at. Code that hides what it does gets past it | `test_attacks.TestCode` |

## The dashboard

`--dashboard` runs a small web server inside NOVA, for you alone. Anything on this computer can try to reach it, and so can any website you have open. It shows whether NOVA is well, what it did, whether its records are in order, and how CIE's versions compare. You can also ask NOVA something, about a file, a web page or its memory if you like, or give it a job of up to five steps. It can also change a file, undo that, test code, look for weaknesses, run a command that only looks, keep memories and use an MCP program you listed. You approve every one of these on the page.

| Threat | What stops it |
|---|---|
| Another device connects to it | It listens only on `127.0.0.1`, which can't be reached from outside this computer. With `--outside` a program you run here passes requests on, see [below](#reaching-it-from-your-other-devices) |
| A website you have open sends it requests | They are refused unless they come from the dashboard's own page. Everything but the empty page needs the sign-in cookie and a second secret that only that page holds |
| A website takes over a name that points to this computer (DNS rebinding) | Only the exact address is answered: `127.0.0.1` and the port of that copy, such as `8642` |
| You mistake one copy of NOVA for another, or its sign-in opens another | Each has its own password, port and cookie, and its page says which copy it is |
| Someone guesses the password | At least 12 characters. After five wrong ones there is a wait, which doubles up to 5 minutes. Wrong guesses are recorded |
| The password file is read | It holds only a salted scrypt hash, which is slow to guess from |
| You walk away signed in | It signs you out after 30 minutes without use, and after 12 hours in any case. Signing in again ends the earlier sign-in |
| Text from a model, file or log runs as code in the page | The page only ever adds plain text, and tells the browser to refuse any code or content that isn't NOVA's own |
| Another site shows the page inside its own, to trick your clicks | The browser is told to refuse it |
| Another program takes the dashboard's address first and shows a false sign-in page | NOVA refuses to start if the address is taken, and holds it alone while it runs. If NOVA says so, don't type your password there |
| A page changes a record or CIE's settings | The databases it shows are opened so that SQLite itself refuses to write. Only a fixed list of work can be started, by name, and none of it promotes, rolls back, restores a backup or talks to ALIA |
| A change is approved without being understood | The box shows every changed line, the tests, the command, or the program's exact input, before the code. Each action has a new code, so reading a file and then changing it takes two |
| It looks for weaknesses, or runs a command, in another folder | The folder must be one named with `--folder` when the dashboard was started, or lie inside one |
| A request adds an MCP program | No request can. Programs are listed only in `nova_programs.json`, which the page never writes |
| Your words go to a cloud model you didn't mean to choose | Only models that Ollama says are stored on this computer are offered. NOVA asks again when you choose one, and before every answer |
| A changed record is shown as if it were true | Nothing a log says is shown unless the whole log passes its check |
| One space's page shows the other's work | It reads only its own space's folder. The shared log of commands and sign-ins is filtered by space |
| The page gets round a check the terminal makes | Both use the same commands, in `actions.py`, which never print or read the keyboard themselves. An approval that whoever is asking doesn't handle is refused |
| Something is approved without you | Each approval shows the whole request and a new 4-digit code to type. One wrong code refuses it, and so does no answer within 5 minutes. The code fits that one question, so an answer to an earlier one can't approve the next |
| Someone else's sign-in sees or approves your work | Work belongs to the sign-in that started it. Signing out, or in again, refuses whatever is waiting and forgets the conversation. An action you had already allowed still finishes, and Activity shows it |
| A notification shows your work to someone else, or approves something | It says only that NOVA needs your answer. Pressing it opens the Ask page and nothing more, and signing out takes it back. It needs your permission in the browser first |
| An answer pretends to be an approval question | Answers are only ever plain text above the form. The approval box appears below them, only when NOVA's own code asks, and a code typed anywhere else does nothing |
| The page opens files it shouldn't | It can open only files in the folders named with `--folder` when the dashboard was started. No request can add one, and each file still needs your approval |
| Many requests at once wear the computer out | One piece of work runs at a time. At most five more wait, and any other is refused |
| Something in the waiting list runs unnoticed | It goes through the same questions when its turn comes. A job runs only after you accept its whole list of steps, and each file or page still needs its own code. Signing out empties the list |
| An answer hides something for the next question | Only the text you were shown is kept in the conversation, without characters that can't be seen |
| Stopping leaves something half done | Stop ends a model's answer at once and throws it away. An action you allowed that has begun, such as changing a file, is left to finish. The page still says what it did, and nothing follows it |
| Requests that are too large, slow or malformed | Small limits on size and time, and a fixed list of addresses |

All of it is proved by `test_dashboard`, `test_work`, `test_attacks_page`, `test_history`, `test_actions` and `test_page`, which runs the page in a real browser.

**What this doesn't stop:** the sign-in keeps out websites and other Windows accounts. It can't keep out a program running as you, or someone at your unlocked computer: either can delete the password file and choose a new password, or use the commands without one. A browser extension you allow on every site can read the page. Another program on this computer can also keep the sign-in waiting with wrong guesses. Starting the dashboard again ends the wait.

### Reaching it from your other devices

`--dashboard --outside NAME` is off unless you type it, each time. NOVA still listens only on `127.0.0.1`. A connection service that you choose, install and run, such as Tailscale, receives the requests over an encrypted connection and passes them on. The rows above still hold, with these changes.

| Threat | What stops it | Proved by |
|---|---|---|
| Someone who can reach the address knows or guesses the password | Each sign-in also takes a 6-digit code from your phone. A code is good once, for about a minute. The answer never says which of the two was wrong | `test_outside` |
| Someone keeps guessing | A wait of one minute after three wrong tries, which doubles up to an hour. [Monitoring](DEPLOYMENT.md#be-told-when-something-is-wrong) tells you after five in a day, and the log shows whether the password was right | `test_outside`, `test_monitor` |
| A device is lost or left open | You are signed out after 10 minutes without use, and after 4 hours in any case. Signing in on another device ends its sign-in too | `test_outside` |
| Someone listens on the way | The page works only at the `https://` name. Its cookie is sent only over encrypted connections and to that one name | `test_outside`, with a real browser and connection |
| The second step is left out, or passed by | NOVA doesn't start without it, and then answers no other name, not even `127.0.0.1` | `test_outside` |
| The key of the second step is read | It is stored encrypted for your Windows account. It is shown once, when you set it up | `test_outside` |

**What this doesn't stop:** a connection service that you can't trust, or whose account someone takes over, since it can see or change what it passes on. A sign-in page that only looks like NOVA's and passes your password and code on at once: check the address. Anyone who can reach the address can keep the sign-in waiting with wrong tries; starting the dashboard again ends the wait. Whoever is signed in can approve actions on this computer, as you can.

## The demo server in Azure

[`deploy/azure`](../deploy/azure/README.md) makes one server for a short demo with made-up data. It is not where your own NOVA runs. The scripts have been tried only with a stand-in for Azure, by `test_azure`.

| Threat | What stops it |
|---|---|
| Someone connects to the server from the internet | It has no rule that lets anyone in, and the script stops if it finds one. You reach its desktop through Azure's own Bastion, after signing in to Azure |
| The release is changed on the way | The server compares its SHA-256 with the one your Cloud Shell worked out, and keeps nothing that differs |
| Someone else downloads the release | It lies in private storage only while it is sent. The address the server uses works for one file, for an hour |
| A false Python is installed | It must be signed by the Python Software Foundation |
| It goes on costing money unnoticed | You see the price and type `yes` first. `delete` removes the whole group and checks that it is gone. `status` shows what is left |
| The script deletes something else | It touches only the group `nova-demo`, and only with the mark that it puts on it |

**What this doesn't stop:** Azure, and anyone who can sign in to your Azure account, can read the whole server. That is why it is for made-up data only. Nothing limits what you spend after a student credit is replaced by a paid plan: a budget only sends alerts.

## The tests on GitHub

`.github/workflows/tests.yml` runs the tests on GitHub's computers for every pull request. A pull request can hold code nobody has read yet, so what matters is what that code could reach.

| Threat | What stops it |
|---|---|
| A pull request's code changes the project | The run may only read the code, and its Git login is not left behind for the tests |
| It takes the Groq key | The tests never get the key. Only the planner job does, and someone with write access has to start that by hand |
| It reaches your files or records | They are never on GitHub. Each run starts on a new, empty computer |
| An action NOVA uses is replaced by a harmful one | Each is fixed to an exact version by its fingerprint |

`.github/workflows/release.yml` builds a release. Someone with write access has to start it by hand, and it builds only from `main`.

| Threat | What stops it |
|---|---|
| The project's code, or a test, changes the project or its releases | The job that runs it may only read. Another job publishes, which runs none of the project's code and takes only a file whose name fits |
| A release is published without passing the tests | Publishing waits for the job that runs them all, and installs the release |
| A published file is swapped, or damaged on the way | `releases add` compares every file with the same commit in your own Git, and the commit must be part of `main` |

`test_releases` checks these rules in the workflows and tries changed files.

**What this doesn't stop:** anyone who can push to the repository can write a workflow that reads the Groq key, so give write access to nobody you wouldn't give the key to. A run that passes shows the tests pass, not that the code is safe, so read a change before you merge it. Protect the GitHub account with two-step login.

## What nothing here stops

- **You approve something harmful.** Read what the question shows. An answer can also be wrong or persuade you to do something yourself.
- **Wrong answers.** These tests are about what NOVA does, not whether it is right.
- **Another program running as you** can change NOVA's code, databases and records, including the stored end of the hash chain. Keep a copy off this computer.
- **A program you approve with `--use`** is not contained.
- **Hostile code inside ALIA** is not contained.
- **A stolen Azure token.** NOVA's limits stop only NOVA. Whoever has the token can use it until it ends, up to what Azure allows. Keep Azure's own spending limit on and the deployment's speed limit low.
- **Wrong prices or a wrong clock.** NOVA works out costs from the prices in `cloud.json`, and the day from this computer's clock. Azure's cost page has the last word.
- **Unusual secrets.** NOVA recognises common shapes of keys, not every one.
- **Reaching across spaces on purpose.** They share one Windows account. A program you approve with `--use`, a Git project whose settings point elsewhere, and the `key_check` and `cie` commands are not held to one space.
- **Someone at your unlocked computer.** NOVA's notes, `nova_memory.db` and ordinary backups are not encrypted. The encrypted backups can be made, but not read, without the password. The key for them can be used by any program running as you.
- **Unknown faults** in Windows, Python, Git or Ollama.

## Still to do

- Review the dashboard again each time it can do something new, and before other people get to use it

## Keeping it true

A new agent, workflow or tool needs a row in `TestPermissions`. A file that gains a new way to act needs one in `TestCode`. A new command needs a test in `TestObedientModel`, and one in `test_attacks_page` if the dashboard can start it. Each of these lists is checked, so a missing row fails a test.
