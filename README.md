# NOVA INTELLIGENCE — Continuous Intelligence Evolution (CIE)

A self-improvement loop for agents that only ever ships **verified** improvements.
Pure Python 3.10+ standard library, SQLite, runs on a laptop in ~2 s per 6 cycles. **£0.**

```
monitor ─► canary check ─► analyse ─► propose ─► Guardian ─► isolated experiment
   ▲                                                                  │
   └──── rollback ◄── canary ◄── promote ◄── deploy gate ◄── Critic ◄─┘
```

| Requirement | Where |
|---|---|
| Persistent telemetry | `telemetry.py` (every task: success, score, latency, error, config, env) |
| Versioned configs | `registry.py` (immutable, content-hashed `agent@vN`, lineage, status) |
| Weakness detection | `improve.find_weaknesses` (abstention, per-category recall, accuracy gap, errors, latency) |
| Improvement proposals | `improve.Proposer` (targeted + bounded local search, schema keys only) |
| Isolated experiments | `improve.ExperimentRunner` (deep-copied configs, `env=experiment`, no Registry handle) |
| Experiment tracking | `proposals` + `experiments` tables |
| Independent Critic | `improve.Critic` (own RNG, **fresh held-out data every review**, paired bootstrap CI, zero golden regressions, latency check) |
| Guardian security | `guardian.py` (schema allowlist, bounds, immutable `permissions`/`model`, forbidden keys, no escalation, policy pin) |
| Audit log | `audit_log.py` (SQLite hash chain with an external anchor; Guardian builds on it, and it works without CIE) |
| Deployment gates | `engine.DeploymentGate.deploy` (Guardian ∧ experiment ∧ Critic → single-use token) |
| Rollback | automatic canary rollback + `rollback` CLI |
| Baseline benchmark | `CIE.report()` on a fixed split never seen by Proposer, experiments or Critic |

## Safety guarantees (enforced and tested)
- `Registry.promote` raises unless it gets a Guardian token for that exact config. Tokens work once, so a replay is refused.
- An unused token expires as soon as the config stops being a candidate or production changes, so an old approval can't be used later.
- Guardian issues that token only if the evidence records an experiment gain and a Critic pass, whoever asks. It trusts the evidence it is given, so this does not stop other Python code in the same process.
- Candidates can't add keys, remove keys, touch `permissions`/`model`, use forbidden keys (`shell`, `exec`, `tools`, `api_key`…), or go out of bounds.
- A changed Guardian policy stops CIE until a human runs it with `--accept-policy-change`.
- The audit log is a SHA-256 hash chain, so `verify` detects edits that do not rebuild the chain. The external anchor below covers edits that do.
- If a cycle is interrupted, its undecided candidates are tested again in the next cycle, with the same checks as any other.
- CIE never edits code. It only tunes declared parameters.
- `Guardian.authorize` refuses requests without a base config to check against. The first deployment goes through `authorize_bootstrap`, which only accepts the declared `DEFAULT`, and only before anything has been promoted.
- The audit chain head is anchored outside SQLite (`<db>.audit-head`), so rewriting the entire chain inside the database still fails `verify`. CIE will not run, and will not write, unless the anchor matches. See [Audit integrity](#audit-integrity-and-anchor-migration).
- `status`, `report` and `verify` open SQLite read-only. They never create a file, schema, policy pin, production record or anchor.
- Every config change is saved in the same transaction as its audit record. Only `promote` (with a token), `rollback` and canary confirmation can change production state.
- A deploy token is used once, enforced atomically by a `PRIMARY KEY`, so two promotions running at once can't share a token.

## Ask NOVA
```bash
python -m nova_intelligence "Which month had the highest sales?" --file sales.csv
```

NOVA suggests an agent, waits for you, runs the task on the local Ollama model, and shows the answer with Critic's label.

- **Nothing runs until you confirm.** Type `y`, another agent's name, or `q`. Enter alone does nothing, so the rest of a pasted request can't confirm by accident. When NOVA can't tell which agent fits, you must name one.
- **It can use** `coder`, `debugger`, `analyst`, `reviewer`, `writer` and `llm` for general questions, and Document Reader with `--read` (see below). `planner` is used only by `--do`. It can't use a cloud model, `reviewed-code` or, except with `--alia`, ALIA. Only `--edit` and `--undo` can change a file, only `--test` runs code, in a sandbox, and `--operate` runs only listed commands that look. Only `--web` uses the internet, and only `--recall` uses what NOVA remembers. `--do` can do both, in steps you accept. The exception is `--use`: it runs a program you listed, which can do more than NOVA itself can.
- **One retry, and only if the request never fully reached the model**, for example because Ollama is still starting. After a timeout or a connection lost part-way, the first attempt may still be running, so NOVA doesn't repeat it.
- **It keeps two databases**, and a third if you use its [memory](#give-nova-a-memory), in the current folder, or in `--data FOLDER`: the task log, `nova_tasks.db`, and the router's own CIE database, `nova_router.db`, created on first use. CIE is told which agent you chose. Neither of these two holds your request, file or answer.
- `--model NAME` picks another model Ollama has. It must run on this computer. Ollama can also offer models that run on its own servers. NOVA asks Ollama about the model before every request, and sends nothing to one of those (`PROVIDER_NOT_LOCAL`).
- `--status` shows whether the model is ready and how its last 50 tasks went. It starts nothing and sends Ollama only the model's name.
- The request and file together can be at most 4,000 bytes, or 1,500 for `analyst`.
- The exit code is 0 for an answer, 1 if there was none or you cancelled, and 2 if NOVA could not start. An answer that Critic labels `FAILED` still exits with 0.

### Ask about a document
```bash
python -m nova_intelligence "How much notice must I give?" --read C:\Users\you\Documents\lease.md --folder C:\Users\you\Documents
```

NOVA shows the file's real path and opens it only after you type the 4-digit code. The answer quotes the line it came from. `--read` looks only in the current folder, or in each `--folder` you give. Unlike `--file`, it isn't limited to 4,000 bytes. See [Reading files](#reading-files) for what it refuses.

### Change a document
```bash
python -m nova_intelligence "Change the rent to 660 pounds" --edit C:\Users\you\Documents\lease.md --folder C:\Users\you\Documents
python -m nova_intelligence --undo --folder C:\Users\you\Documents
```

NOVA asks twice, with a new code each time: to read the file, then to change it. The second question shows every removed (`-`) and added (`+`) line. **Read those lines before you type the code**, because the model sometimes changes something you didn't ask for. The file and request together can be at most 1,500 bytes, about 25 lines, and an edit can take a minute and a half.

`--undo` puts back the newest change, after showing you the difference and asking. To choose another one, add the id NOVA printed: `--undo 20261227-162042-2fbb8d`. Give the same `--data` folder as for the edit, because that is where the backups are. See [Changing files](#changing-files).

### Check a project for weaknesses
```bash
python -m nova_intelligence --defend C:\Users\you\code\shop
```

NOVA looks through the code in one project of yours, and nowhere else. No model is used, so the same code always gives the same result. It asks once before it reads the folder. Nothing in the project is run or attacked, and nothing is sent anywhere.

| It finds | NOVA can fix it |
|---|---|
| Certificate checks switched off (`verify=False` and similar) | Usually |
| `yaml.load` that can run hidden code | Usually |
| Flask's debug mode switched on | Yes |
| Passwords and keys in any text file, shown only by file and line | No |
| Data loaded with `pickle` | No |
| Text run with `eval` or `exec` | No |
| Commands and database queries put together from text | No |
| Temporary file names another program could take | No |

- **You approve each fix** after seeing every changed line. NOVA keeps a copy, and `--undo` puts it back.
- **FIXED means the same check passes now**, while it still catches a test case with the weakness. It doesn't mean the program still works, so run your own tests. Turning certificate checks back on, for example, breaks a connection that relied on a bad certificate.
- **It is a first look, not a security review.** Except for keys, it checks only Python. It can miss weaknesses and report harmless code. Made-up keys listed in `tests/fake_keys.txt` are left out, as in [the key check](#check-for-keys).
- **It leaves out** names that start with a dot, such as `.env`, and folders such as `node_modules` and `venv`. It lists every other file it couldn't check.
- It ends with exit code 0 if nothing is left, 1 if something is or it stopped, and 2 for an error.

### Test a Python file
```bash
python -m nova_intelligence --test C:\Users\you\code\prices.py --folder C:\Users\you\code
```

The model writes a few tests for the file and NOVA runs them in a sandbox, cut off from your files and the network. NOVA asks twice, with a new code each time: to read the file, then to run the code and tests, which it shows in full. Your file is never changed. Add a request in quotes to say what the code should do.

**Neither result is proof.** A pass means the code did what the model's tests expect, and they may miss the mistake. A failure means either the code or the test is wrong, so look at the line shown. The file can be at most about 1,800 bytes and must work on its own, with only Python's standard library. It can take up to two minutes. Windows only. See [Running code](#running-code).

### Ask about this computer or a Git project
```bash
python -m nova_intelligence "Show the last 5 commits" --operate --folder C:\Users\you\code\project
```

The model picks one command from a short fixed list. NOVA shows you the exact command and runs it only if you type the code. You then see Git's or Windows' own output. The model never sees it, so nothing in it can steer the model.

- **Git:** changed files, exact changes, recent commits, one commit, and branches. `--folder` must be the project's top folder.
- **Windows:** free disk space, memory, the programs using most memory, the Windows version and last start, running services, and open ports.
- **Nothing on the list changes anything**, and there is no GitHub access. Asked to push, delete or stop something, NOVA has no command for it. The model may then pick a harmless one, so read what NOVA says it will show.

Windows only, with Git for Windows installed for all users. See [Running commands](#running-commands).

### Ask about a web page
```bash
python -m nova_intelligence "When was Python 3.13.0 released?" --web https://www.python.org/downloads/release/python-3130/
```

NOVA shows the exact address and opens that one page only after you type the code. Researcher answers from it and quotes the words it relied on. If the page has moved to another site, NOVA asks again with a new code.

- **You choose the page.** There is no web search, and the model can't choose an address or follow a link.
- **The site sees** your internet address and which page you opened, as with a browser, but not your question.
- **The page may be wrong**, so the answer is a draft. Expect about a minute on a computer without a graphics card.

See [Reading web pages](#reading-web-pages) for what it refuses.

### Give NOVA a memory
```bash
python -m nova_intelligence --remember "My dentist is Dr Tamm."
python -m nova_intelligence --recall "Who is my dentist?"
python -m nova_intelligence --memories
python -m nova_intelligence --forget 1
```

- **You approve every save.** NOVA shows the exact text and saves it only after you type the code. No model can save, change or delete a memory.
- **You can see and delete all of it.** `--memories` lists every note with its number. `--forget` shows the note, asks, and deletes it for good.
- **Only `--recall` uses it.** Memory Keeper answers from your notes and quotes the one it used. It takes 10 to 50 seconds without a graphics card.
- **It stays on this computer,** in `nova_memory.db` in the current folder or `--data FOLDER`. Use the same folder each time. The file is **not encrypted**, so anyone who can open your files can read it.
- **Don't save passwords, PINs or keys.** NOVA refuses text that looks like one, but can't recognise them all.

See [Memory](#memory) for its limits.

### Use an MCP program
MCP is a standard way for AI programs to use tools made by others. List the programs you want NOVA to use in `nova_programs.json`, in the current folder or in `--data FOLDER`:

```json
{"mcpServers": {"notes": {"command": "C:\\Tools\\notes.exe", "args": ["C:\\Users\\you\\notes"]}}}
```
```bash
python -m nova_intelligence --connect
python -m nova_intelligence --connect notes
python -m nova_intelligence --use notes "Save a note: buy milk"
```

- **`--connect`** alone shows which programs are listed. With a name, NOVA asks before it starts the program, then shows you everything the program says about its tools and asks whether to accept them.
- **`--use`** has the model pick one accepted tool. NOVA shows the program, the tool and the exact input, and asks **every time**.
- **Read the tool's name before you type the code.** The model can pick one that does something else. Values are used only if they are in your request, so write them out in full.
- **An approved program isn't held back.** It can do anything on this computer that you can, including use the internet. List only programs you trust.

Windows only. NOVA has been tested with a small program of its own, not yet with one made by someone else. See [MCP programs](#mcp-programs) for the limits.

### Do a job of several steps
```bash
python -m nova_intelligence --do "Read sales.csv, find the worst month and write a short memo about it"
```

NOVA suggests the steps, waits for you, then runs them one at a time and shows every result.

- **Nothing runs until you accept the whole list.** Type `y`, `e` to type your own steps, or `q`. Check the list first: the local model often picks a wrong helper or leaves something out (see [the results](#workflows)). If its plan can't be used, NOVA asks you for the steps.
- **Your own steps** look like `analyst: find the worst month`. The helpers are `read` (a file), `web` (a page), `notes` (what NOVA remembers), `reader`, `analyst`, `writer`, `coder`, `debugger` and `reviewer`. `reader` and `analyst` get the opened files and pages themselves. The others get everything not used so far. The list shows which steps each one uses. To choose, end the step with `(uses 1, 3)`.
- **Steps only look and write answers.** None can change a file, save a note, send anything, or run code, a command or an MCP program.
- **You still approve each file and page** as it is opened. Accepting the list doesn't do that.
- **Files and pages come from your own words.** NOVA's code finds them in your request. The model can't add one, and nothing in a file, page or answer can change the steps. Put a file name with spaces in quotes, or write its full path.
- **The job stops** at the first step that fails or finds nothing, and when a check proves an answer wrong. Earlier answers stay on screen. Ctrl+C also stops it. It can't be continued later, because that would mean saving your text.
- **The last answer builds on the others**, so a mistake in one can carry through. Read them all. NOVA names the steps that no check applies to.
- **At most five steps**, counting each file and page. Long text is cut to the parts that share the most words with the step, and NOVA says so. Tables and code are never cut: the job stops instead.

### Talk to ALIA
```bash
python -m nova_intelligence "Suggest a name for my project" --alia C:\path\to\ALIA
```

NOVA starts the [sandbox copy of ALIA](#what-the-alia-sandbox-does-and-doesnt-do), asks for its password at a hidden prompt, and passes on your questions until you press Enter alone. Then it logs out and stops ALIA. If NOVA is closed or killed, Windows ends ALIA with it.

- **It isn't your own ALIA.** The sandbox has its own database, so it doesn't know what your ALIA remembers. NOVA never opens that database.
- **Your password** is not shown, saved, logged or accepted on the command line. Set it up once with `python -m nova_intelligence.alia.live_test --alia C:\path\to\ALIA`.
- **ALIA's memory commands**, such as "Remember that…", are refused here.
- **If ALIA stops or gets stuck**, NOVA starts it again and tells you. It does not repeat your question, because ALIA may already have acted on it. If only the login expired, NOVA logs in again and sends the question, since ALIA had refused it.
- NOVA checks before every question that ALIA's model runs on this computer. The sandbox always uses `qwen2.5-coder:3b`.

[docs/ALIA_ADAPTER.md](docs/ALIA_ADAPTER.md) describes how the two connect.

### Open the dashboard
```bash
python -m nova_intelligence --dashboard
```

This opens a page in your browser. The first time, you choose a password of at least 12 characters at a hidden prompt. Keep the window you started it from open, and press Ctrl+C there to stop it.

| Page | What it shows |
|---|---|
| Ask | A conversation with NOVA. You can ask about a file, a web page or what NOVA remembers, and approve what it needs. You can also give it a job of several steps, or have it do any of the work listed below |
| Health | The local model, the task log, the model's last answers, CIE's records, and room on the disk. For the sandbox and ALIA it shows how the last use went, because NOVA starts them only when you ask |
| Activity | Every task, action, command and sign-in NOVA recorded, newest first. You can pick those you approved, those that were not done, or those meant for a cloud model. It looks again every 10 seconds, except while you read older entries |
| Records | Whether every record passes its check, as with [`--verify`](#check-novas-records), and when the last backup was made |
| Improvement | How the first version of each part CIE improves compares with the one in use, what was tried, and which versions were used |

Under "What should NOVA do?" on the Ask page:

| Choice | Same as |
|---|---|
| Change a file, undo a change | `--edit`, `--undo` |
| Test a Python file | `--test` |
| Look for weaknesses in a project | `--defend` |
| Answer from Git or Windows | `--operate` |
| Remember, show and forget | `--remember`, `--memories`, `--forget` |
| Show, review and use an MCP program | `--connect`, `--use` |

The box that asks for your approval shows every changed line, the tests, the command or the program's exact input, with a new code for each. Backups, restoring and ALIA still need the commands above, and CIE's versions change only with [its own commands](#usage).

**Model:** at the bottom of the page you can choose another model that Ollama has stored on this computer. Models that run on Ollama's own servers are never offered. The choice holds until the dashboard stops, and then `--model` counts again.

- **It follows the same rules as the commands.** NOVA suggests an agent and runs nothing until you choose one. Opening a file or a page shows you exactly which, and you type a new 4-digit code to allow it once. A wrong code refuses it, and so does no answer within 5 minutes.
- **A button at the top tells you** when NOVA needs your answer while you look at another page.
- **Windows can notify you too**, if you press "Notify me" at the bottom of the Ask page and allow it in your browser. It appears only while you're looking at something else, and says only that NOVA waits, never what for. The page has to stay open. After a few minutes in the background, a browser may slow it down, so the notification can come a minute late. To turn it off, use your browser's settings for the page.
- **It opens, changes and checks files only in the folders you name** when you start it, such as `--dashboard --folder C:\docs`. Without `--folder` that is the current folder, or the space's own folders with `--space`.
- **The general assistant (`llm`) sees the conversation so far**, as much as fits in 4,000 bytes. The other agents see only the question in front of them. Answers about files, pages and memories are not passed on.
- **The conversation isn't saved.** It is gone when you sign out, start a new one or stop NOVA. The task log records that a task ran, not what it said.
- **A job runs only after you accept its steps**, and each file or page in it still needs its own code. The page shows which step is running.
- **One thing at a time.** Up to five more requests wait for their turn, and you can remove any of them. Signing out empties the list.
- **Stop** ends a model's answer at once and throws it away. The model may work on unseen for up to two minutes, so the next answer can take longer. An action that has begun, such as changing a file, is left to finish. The page still says what it did, and nothing follows it.

- **Records hold no message text**, so Activity can't show your requests or the answers. If a log fails its check, nothing it says is shown.
- **Improvement asks both versions the same questions again**, which takes a few seconds the first time. They are made-up messages or fixed examples, so real use can differ. CIE's own notes on what it tried are not protected by a hash chain, as [explained below](#check-novas-records).
- **"Last backup" is only what NOVA recorded.** It can't tell whether you still have that backup.

- **Only this computer can open it**, unless you [allow your other devices](#open-the-dashboard-from-your-other-devices), at `http://127.0.0.1:8642/`, or [another number](#keep-development-testing-and-production-apart) for the other copies. The name `localhost` is refused on purpose. It fits a small window, too.
- **If NOVA says its address is taken**, another NOVA may be showing the dashboard. If not, some other program is using the address, so don't type your password there.
- **You are signed out** after 30 minutes without use, after 12 hours, or when you sign in somewhere else. After five wrong passwords you have to wait, 15 seconds at first and up to 5 minutes. Starting the dashboard again ends the wait.
- **If you forget the password**, delete `.nova\dashboard.json` in your user folder and choose a new one. That file holds only a scrambled form of it, and backups leave it out.
- **Each start, sign-in and wrong password is recorded** in `.nova\nova_tasks.db`, without the password.
- With `--data FOLDER` or `--space NAME`, it shows that folder or space, and only that one.

The sign-in keeps out websites and other Windows accounts. It doesn't keep out someone using your own Windows account, or a program running as you. See the [threat model](docs/THREAT_MODEL.md#the-dashboard).

### Open the dashboard from your other devices
This is off unless you turn it on, each time you start the dashboard:

```bash
python -m nova_intelligence --dashboard --outside my-pc.example.ts.net
```

NOVA itself still answers only this computer. You also need a **connection service** on this computer. It gives you an address starting with `https://`, encrypts the connection, and passes requests on to `127.0.0.1:8642`, or the [port of another copy](#keep-development-testing-and-production-apart). NOVA doesn't install, start or change one, and you don't need to open anything in your router or firewall.

1. Set up the service, and give NOVA the name it shows, without `https://`. It must pass that name on unchanged. With [Tailscale](https://tailscale.com/kb/1312/serve) the command is `tailscale serve 8642`, which works until you press Ctrl+C.
2. The first time, NOVA shows a key to type into an authenticator app on your phone, and asks for the code the app then shows.
3. Open the `https://` address on your phone, or on this computer. While `--outside` is on, `http://127.0.0.1:8642/` is refused.

- **Each sign-in takes the password and a new code.** A code works once.
- **The limits are tighter.** After three wrong tries you wait a minute, then longer, up to an hour. You are signed out after 10 minutes without use, and after 4 hours.
- **Whoever signs in can do what you can do on the page**, including approving changes to files.
- **If you lose the phone**, delete `.nova\second.json` in your user folder and set it up again. Each copy has its own, and backups leave it out.
- **To turn it off**, stop the dashboard and the service.

| Service | Who can reach the sign-in page | Cost and terms, checked in December 2026 |
|---|---|---|
| [Tailscale](https://tailscale.com/pricing) | Only devices in your own private network. Don't use its Funnel, which opens it to everyone | Free for non-commercial use only. For a business, from $8 per user a month |
| [Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/applications/configure-apps/self-hosted-public-app/) | Everyone on the internet, unless you add its access rules | Needs your own domain. Read its terms before business use |

Check the terms again before you use one, above all for a business.

### Keep development, testing and production apart
```bash
python -m nova_intelligence --dashboard --env production
```

There are three copies of NOVA, so that trying something out can't touch your real notes and records:

| Copy | For | Where it keeps its data | Dashboard |
|---|---|---|---|
| `development` | Working on NOVA itself. You get it without `--env` | The current folder, or `--data` | `http://127.0.0.1:8642/` |
| `testing` | Trying a new version, with made-up data | `.nova\testing\data` in your user folder | `http://127.0.0.1:8643/` |
| `production` | Your real work | `.nova\production\data` in your user folder | `http://127.0.0.1:8644/` |

- **Each has its own** notes, records, dashboard password, log of commands and [spaces](#keep-personal-and-commercial-work-apart). NOVA makes the folder the first time you use a copy. For testing and production, `spaces.json` goes in the copy's own folder, such as `.nova\production\spaces.json`.
- **No copy opens another's folders**, whichever way you name them, and that includes the folders of its spaces. If a copy's `spaces.json` has a mistake, no copy runs until you correct it.
- **Once a copy exists, `--folder` can't be a folder that holds it**, such as your whole user folder. Name a smaller one.
- **To start production with the data you have now**, back that up and restore it there. This copies it and leaves the original alone:

```bash
python -m nova_intelligence --backup E:\backups --data FOLDER
python -m nova_intelligence --env production --restore E:\backups\nova-backup-20261229-153000
```

- **A backup of testing or production goes back only to its own copy**, so private data doesn't end up in a test, nor made-up data in your real work. Backups from before 30 December 2026 don't say which copy they are from, and count as development.
- The page and each command that uses `--env` say which copy they are.
- Testing and production run the code of the folder you are in, until you give them a [release](#update-testing-and-production-with-releases).

This guards against mistakes. It is not a wall: whoever uses your Windows account can open all three. The separate `cie`, `routing`, `quality` and `key_check` commands know nothing of the copies and use the files you name, or the current folder. ALIA has one sandbox, which all copies share.

### Update testing and production with releases
A release is a numbered copy of NOVA's code that never changes. Once production has one, your work on NOVA can't break it.

```bash
python -m nova_intelligence.releases make
python -m nova_intelligence.releases use 0.1.0 --env testing
python -m nova_intelligence.releases use 0.1.0 --env production
python -m nova_intelligence.releases list
python -m nova_intelligence.releases back --env production
```

- **`make`** copies the code that is committed in Git to `.nova\releases`, and refuses if anything is not committed. The number is `__version__` in `nova_intelligence/__init__.py`, so change that and commit it before each new release. `make` doesn't run the tests, so do that first, or [let GitHub build the release](#build-a-release-on-github).
- **`use`** updates a copy in this order: it backs up all the copy's data, tries the release on a throwaway copy of that data, and only then switches. If a step fails, nothing changes. The trial starts the release, reads the notes, writes to the task log and checks every record. It doesn't use the model.
- **Production takes only a release that testing uses or used.** A release you went `back` from in testing doesn't count.
- **`back`** returns to the release before, after the same backup and trial, and keeps your newer notes. If the older release can't work with today's data, NOVA says so and changes nothing. Add `--restore-data` to also put back the data from just before the update. What was there since is set aside in a folder beside it, not deleted.
- **After that, `--env production` runs that release**, not the code of the project folder you start it from. `--env testing` runs its own. NOVA checks the release's fingerprints each time. If a file is missing, changed or added, it refuses to run, and never uses other code instead.
- **Stop that copy's dashboard first.** NOVA refuses to update a copy while its dashboard is open.
- **If your work in the project folder breaks NOVA itself**, start from a release: go to `.nova\releases\0.1.0` in your user folder and use the same commands there.

The backups are in `.nova\production\backups` and `.nova\testing\backups`, on the same drive and not encrypted, so also keep [encrypted ones](#keep-encrypted-backups-off-this-computer) elsewhere. NOVA never deletes them, nor old releases. They leave out what [`--backup`](#back-up-novas-data) leaves out, the dashboard password, the log of commands and `spaces.json`, none of which an update changes. `--alia` works only from the project folder, not from a release. Like every fingerprint here, these show damage, but someone who can change both a file and its fingerprint can hide it.

### Build a release on GitHub
GitHub can run all the tests on a clean computer and build the release only if they pass. It never does so by itself:

1. Merge the new `__version__` into `main`.
2. On GitHub, open **Actions**, choose **Release**, then **Run workflow** on `main`. It takes about 12 minutes.
3. Update your project folder with `git pull`, and download `nova-VERSION.zip` from **Releases** on GitHub.
4. Take it in, then try it in testing first, as [above](#update-testing-and-production-with-releases):

```bash
python -m nova_intelligence.releases add Downloads\nova-0.1.0.zip
```

- **`add` doesn't trust the file.** Its code must be part of `main` on GitHub, as your project last saw it, and every file must be exactly as in your own Git. Otherwise nothing is added.
- **A number is published once.** If it is taken, the build stops before the tests.
- **It uses your GitHub Actions minutes**, like the tests on each pull request. Each file stays on GitHub, where only people who can see the project can download it.
- GitHub never reaches your computer. Nothing is installed until you add it and choose `use`.

### Show NOVA on a server in Azure
[deploy/azure](deploy/azure/README.md) has a script and instructions for a temporary demo with made-up data: what it costs, how to make it, update it, go back and delete it. Nothing is made until you run it with your own Azure account. It isn't a place for real or commercial work.

### Keep personal and commercial work apart
```bash
python -m nova_intelligence "Summarise this contract" --read C:\Work\contract.md --space commercial
```

Without this, NOVA has one set of records and notes per `--data` folder, and may look in any folder you name. To give each side its own, list them in `.nova\spaces.json` in your user folder:

```json
{
  "personal": {"data": "C:\\NOVA\\personal", "folders": ["C:\\Users\\you\\Documents"]},
  "commercial": {"data": "C:\\NOVA\\commercial", "folders": ["C:\\Work"]}
}
```

Create the `data` folders yourself. They start empty, so NOVA begins each one with no notes or records. From then on:

- **`--space NAME` uses only that space**: its task log, memory, router, program list and backups, and files in its folders. It replaces `--data`. A file or folder outside its own folders is refused.
- **A command without `--space` can't use either one.**
- **The two may not share a folder**, and links and short names are followed to the real folder first. If the file has a mistake, NOVA runs nothing until you correct it. NOVA never writes to it.
- **A backup belongs to its space**, and can only be restored there. On a new computer, write `spaces.json` first, don't create the `data` folder, then use `--restore BACKUP --space NAME`.
- **ALIA is the personal assistant**, so `--alia` is refused with `--space commercial`.

This guards against mistakes and against text that tries to mislead the model. It is not a wall between people: whoever uses your Windows account can open both. These still reach beyond a space: an MCP program you approve with `--use`, a Git project whose own settings point elsewhere, and the separate `key_check` and `cie` commands, which take any folder you give them. For a stronger wall, use a second Windows account.

### Check NOVA's records
```bash
python -m nova_intelligence --verify --data FOLDER
```

This checks every record NOVA keeps in a folder, then lists what it did: how many steps, how many were for a cloud model, how many you approved, and the newest ten. Entries made before 28 December 2026 don't say which model was meant, so they aren't counted as cloud. It changes nothing in that folder and uses no model. The exit code is 0 if everything passed, 1 if something is wrong or there is nothing to check, and 2 if it could not run.

| Record | What is checked |
|---|---|
| Task log, CIE and router | No entry was changed, added or removed. CIE's settings, and which one is in use, match its log |
| Memory | The file is not damaged. A note changed by another program would not show |
| Backups of changed files | Each still matches its fingerprint |
| Reviewed programs | The file can be read. A change by another program would not show |

It does not cover CIE's performance measurements. Someone who can rewrite both a log and its `.audit-head` file, or who deletes both, can hide it, so keep a copy off this computer.

**Backups, restores and checks are recorded too,** and so are the [dashboard](#open-the-dashboard)'s starts and sign-ins, and every command refused because of your two spaces. They go in a log of their own, `.nova\nova_tasks.db` in your user folder, because a check must not change the folder it checks. It holds the command, the space and the result, but no paths. If it can't be written, NOVA says so and carries on, since you need these commands most when something is broken. Check it with `--verify --data C:\Users\you\.nova`. `--backup` includes it only if you back up that folder as well.

### Back up NOVA's data
```bash
python -m nova_intelligence --backup E:\backups --data FOLDER
python -m nova_intelligence --restore E:\backups\nova-backup-20261228-153000 --data NEW_FOLDER
```

`--backup` copies NOVA's data into a new, dated folder inside the one you name. It covers the task log, CIE, the router, memory, earlier versions of changed files, your MCP program settings, and the daily count for cloud models. You can run it while NOVA is working.

- **Each backup is tested before it counts.** NOVA restores it into a throwaway folder, checks every record, adds an entry to each log there, then deletes that folder. If anything fails, no backup is kept.
- **Records that fail `--verify` are not backed up.** Copy that folder by hand, so the evidence stays as it is.
- **Your data is only read.** A backup never replaces an older one, and you decide when to delete one.
- **It is not encrypted.** It can hold your notes and earlier versions of your files, so keep it somewhere private. Notes you delete later stay in older backups.
- **Keep one off this computer**, for example an [encrypted one](#keep-encrypted-backups-off-this-computer). NOVA tells you if the backup is on the same drive as its data.

`--restore` checks each file's fingerprint, then every record, and puts them in the folder named with `--data`. That folder must not exist yet, so nothing is overwritten. NOVA goes on from the day of the backup, and anything newer is missing. Use the restored folder by giving it as `--data`.

Neither uses a model or asks for a code: you type the command and the folder yourself. ALIA's sandbox is not included, because it can be set up again. The exit code is 0 if it worked and 2 if it did not.

### Keep encrypted backups off this computer
```bash
python -m nova_intelligence.offsite setup --env production --to FOLDER
python -m nova_intelligence.offsite run --env production
python -m nova_intelligence.offsite check FILE
python -m nova_intelligence.offsite schedule --env production --at 19:00
```

`FOLDER` can be on another drive, or a folder that Google Drive or OneDrive copies to the internet. Nothing is set up or scheduled until you use these commands.

- **`setup`** asks you to choose a password. **Without it nobody can open these backups, not even you.** Keep it somewhere other than this computer, such as a password manager.
- **`run`** makes the backup now, and puts it in the folder as one encrypted file. It holds an ordinary [backup](#back-up-novas-data), which was restored and checked first, and the copy's settings: the log of commands, the dashboard's password hash, the list of spaces and which release it uses. The file is read back and decrypted before it counts.
- **`check FILE`** asks for the password, opens the file in a throwaway folder and restores it there. Do this after the first backup, and now and then, on another computer if you can.
- **`schedule`** has Windows do `run` every day, as you and without a window, while you are signed in. If the computer was off or asleep, it runs once you are back. `unschedule` stops it. If you move the project folder, do both again.
- **Personal and commercial data go in separate files.** If one fails, the others are still made.
- **Old files are never deleted**, so delete them yourself when there are too many. Notes you delete later stay in older files.

To get your data back, on this computer or another Windows computer with NOVA:

```bash
python -m nova_intelligence.offsite open FILE --to NEW_FOLDER
```

It asks for the password, puts everything in the new folder, and shows the `--restore` command for the data. The settings are in `NEW_FOLDER\settings`, for you to copy back if you want them. The new folder is not encrypted, so delete it afterwards.

The encryption is AES-256 in GCM mode, done by Windows, with a key made from your password by scrypt. NOVA keeps the key so that the schedule needs no password, encrypted for your Windows account. The date and the names of the copy and space can be seen in a file's name. Leave out `--env` to back up development, and name its folder with `--data` at `setup`.

### Be told when something is wrong
```bash
python -m nova_intelligence.monitor check --env production
python -m nova_intelligence.monitor try-alert
python -m nova_intelligence.monitor schedule --env production
```

- **`check`** looks at everything a copy keeps, in both spaces, and changes nothing: whether its records were changed or damaged, the disk, the encrypted backups, wrong passwords, and the files of its release.
- **`try-alert`** shows a Windows notification, so you know that they reach you.
- **`schedule`** has Windows look every hour while you are signed in, or every `--minutes` you choose. `unschedule` stops it. Nothing is scheduled until you use this.

You get a notification for each new problem, and one a day while it lasts: a changed or damaged record or release, less than 2 GB free, an [encrypted backup](#keep-encrypted-backups-off-this-computer) that failed or is over two days old, or 5 wrong passwords in a day. It says what is wrong, but shows none of your data, as others may see your screen. If Ollama isn't running, `check` shows it, but you get no notification.

Monitoring can't tell you that it stopped itself, or that the computer is off. The dashboard's Records page shows when it last looked. Windows can also hold notifications back, for example with Focus assist.

### Check for keys
```bash
python -m nova_intelligence.key_check
```

This looks for keys and passwords in the current Git project, with all its history and commit messages, and in NOVA's records. It shows where one is, never the key itself. `--data FOLDER` names the folder that holds the records. The test suite runs it on this repository, so a key can't be added unnoticed. It knows the common shapes of keys, so it can miss an unusual one. If it finds a real key, replace that key at once: Git still holds it after you delete it.

## Orchestration security boundary
[docs/THREAT_MODEL.md](docs/THREAT_MODEL.md) lists what could go wrong, what stops it, which tests prove it, and what nothing here stops. `tests/test_attacks.py` runs every command that uses a model, with one that says whatever an attacker wants, and `tests/test_attacks_page.py` does the same for the dashboard. [docs/TESTING.md](docs/TESTING.md) lists which tests cover which part.

- **Permissions come from policy, never from the caller.** `ContextAuthority` maps principals to permissions and HMAC-seals every `ExecutionContext` it issues. The runtime rejects hand-built contexts, contexts from another authority, and sealed contexts with edited fields (`CONTEXT_NOT_ISSUED`). With no authority, the runtime denies everything.
- **The agent registry is sealed** after the runtime is composed, so nothing can register a zero-permission agent later.
- **Provider permissions can't be downgraded.** Declarations are unioned across the class hierarchy, and any provider with a non-loopback `base_url` needs `llm:cloud`. The router no longer exposes raw provider objects.
- **ALIA memory commands need their own permission.** With only `alia:chat`, NOVA refuses messages that ALIA would run as memory commands, such as "Remember that…" or "List my memories"; they also need `alia:memory`. This does not hide memories: ALIA may use them when it answers ordinary chat, so give `alia:chat` only to callers who may see them.
- **Trust boundary:** these controls protect against untrusted tasks, requests and model output. Python code running inside the same process is trusted. The ALIA sandbox is **not** a place for untrusted code (see below).

### Time limits
Each agent has a total time limit per task: 150 s for `llm` and the specialist agents, 220 s for `alia` and 60 s for any other agent that doesn't set its own. Network timeouts can't do this alone, because they restart whenever a little data arrives.

- **Change an agent's limit** with `NovaRuntime(..., time_limits={"llm": 90})`. If you give a provider a timeout longer than its agent's limit, raise the limit as well.
- **Ask for less on one task** with `Task(..., time_limit=30)`. Asking for more than the agent's limit has no effect.

| Result code | Meaning |
|---|---|
| `TASK_TIMEOUT` | The task passed its total limit |
| `AGENT_BUSY` | The agent, or another using the same models, is still finishing a task that timed out, so this one did not run |
| `PROVIDER_NOT_LOCAL` | Ollama would run the model on another computer, so nothing was sent |
| `PROVIDER_UNREACHABLE` | The request never fully reached the model, so it is safe to send again |
| `PROVIDER_LIMIT_REACHED` | The request could pass the daily limit you set, so nothing was sent |
| `PROVIDER_TIMEOUT`, `ALIA_TIMEOUT` | The model or ALIA did not answer within its network timeout |

**A timeout stops the waiting, not the work.** Python can't stop a running thread, so a timed-out request may still finish in the background, and anything it changed stays changed. Check before you repeat it. An agent that never ends stays busy until NOVA restarts. Agents that change files or run commands should do so in a separate process that can be killed.

### What the ALIA sandbox does and doesn't do
It keeps a test copy of ALIA away from your real ALIA **by configuration**:
- its own database inside NOVA's `.sandbox` folder, never ALIA's real one or `nova_cie.db`
- a clean environment: no API keys or secrets are inherited from NOVA
- local Ollama only, with proxy settings that lead nowhere for anything else
- automatic memory extraction off

NOVA checks these rules each time and refuses to start ALIA if one fails. NOVA also never uses a system proxy when it talks to ALIA, so the password stays on this computer.

It does **not** contain hostile code. ALIA runs as your own Windows user, so it can read your files, start programs and open network connections. Use a separate account, virtual machine or container for code you don't trust.

NOVA also locks the settings while ALIA runs. If anything in ALIA, such as its own `.env` loader, tries to add, change or remove an ALIA setting, API key or proxy setting, ALIA stops at once and the sandbox log names the setting. This catches mistakes, not hostile code.

```python
from nova_intelligence import NovaRuntime
from nova_intelligence.orchestration import ContextAuthority, Task, TaskLog
from nova_intelligence.providers import OllamaProvider, ProviderRouter

authority = ContextAuthority.from_policy_file("policy.json")   # keep outside NOVA's writable paths
router = ProviderRouter({"ollama": OllamaProvider("qwen2.5-coder:3b", temperature=0)})
with TaskLog("nova_tasks.db") as log:     # keep it open for as long as NOVA runs
    runtime = NovaRuntime(router, authority=authority, task_log=log)
    ctx = authority.issue("anfal")        # after you have authenticated the caller
    runtime.execute(Task("t1", "llm", {"messages": [{"role": "user", "content": "Hi"}]}, {}), ctx)
    runtime.execute(Task("t2", "coder", {"request": "Rename x to price.", "material": code}, {}), ctx)
```

### Using Groq
Groq runs larger models than this computer can. NOVA uses it only for a task that names it, by a requester who holds `llm:cloud`. It is never a fallback, and `python -m nova_intelligence "..."` can't use it.

```python
limit = DailyLimit("nova_usage.db", "groq", requests=100, tokens=200_000)   # both from nova_intelligence.providers
router = ProviderRouter({"ollama": OllamaProvider(), "groq": GroqProvider(limit)})
Task("t1", "planner", {"request": "...", "provider": "groq"}, {})
```

- **The daily limit isn't optional.** At the limit the result is `PROVIDER_LIMIT_REACHED`, and nothing is sent. A day starts at midnight UTC.
- **It counts the most a request could use before sending it,** then corrects that from Groq's own figure. Without a figure the larger number stands, so NOVA can stop early but not late.
- **It guards against accidents.** Deleting `nova_usage.db` resets it, and other programs using your key aren't counted. Set a limit in your Groq account as well if you add a payment method.
- **The key** is read from the `GROQ_API_KEY` environment variable and sent only to `api.groq.com`. NOVA doesn't read `.env` files, though Git now ignores them.
- NVIDIA has no such limit yet.

### Specialist agents
Each one has a single job, fixed instructions and its own permission. All use the same model router as `llm`.

| Agent | Permission | Job |
|---|---|---|
| `coder` | `agent:coder` | Writes and edits Python |
| `reviewer` | `agent:reviewer` | Looks for mistakes in code and names the line |
| `writer` | `agent:writer` | Writes and edits prose |
| `debugger` | `agent:debugger` | Explains an error and returns repaired code |
| `analyst` | `agent:analyst` | Answers questions about data or text |
| `planner` | `agent:planner` | Suggests the steps of a job, for `--do` |
| `reader` | `agent:reader` | Answers a question from a document and quotes it |
| `editor` | `agent:editor` | Rewrites a small file with one change |
| `tester` | `agent:tester` | Writes tests for a Python file |
| `operator` | `agent:operator` | Picks one command from a fixed list |
| `researcher` | `agent:researcher` | Answers a question from a web page and quotes it |
| `memory-keeper` | `agent:memory-keeper` | Answers a question from the user's saved notes and quotes one |
| `connector` | `agent:connector` | Picks one accepted tool of an MCP program and fills in its input |

- **Input** is a `request`, optional `material` to work on, and an optional `provider`. A task can't replace an agent's instructions. A cloud provider still needs `llm:cloud`, and there is no automatic fallback.
- **At most 4,000 bytes** of request and material together, about 100 lines of code. For `analyst` it is 1,500, because tables take longer to read, and also for `editor`, which has to write the whole file out again. For `tester` it is 1,800, and for `operator` 1,000. Longer input is refused (`INPUT_TOO_LONG`), because Ollama silently drops what doesn't fit and a computer without a graphics card can't read more in time.
- **One model, one queue.** If one of these agents or `llm` times out, the others get `AGENT_BUSY` until it ends. ALIA is a separate program, so this doesn't cover it.
- **Every answer is a draft.** Code has not been run, a review approves nothing, and hidden instructions in the material may still influence the model.
- **Code does the Analyst's arithmetic.** For a comma or tab-separated table with a header, NOVA works out totals, averages, highest, lowest and group totals, and gives them to the model.
- **Planner only suggests.** Each step must be `reader`, `analyst`, `writer`, `coder`, `debugger`, `reviewer` or `notes`, with at most 5 steps. Any other plan is refused (`PLAN_NOT_ALLOWED` or `PLAN_UNREADABLE`). The steps are in `output["steps"]`, and nothing runs them unless a person accepts them in `--do`. An allowed step can still be the wrong one, so check a plan before you follow it.
- They don't call each other, use tools or open files. Only the orchestrator passes work on, in a workflow.

### Choosing the agent
`runtime.route("...")` suggests an agent for a request. It uses a small trained classifier like CIE's, not a language model, so it takes well under a millisecond. **It only suggests:** nothing runs, and permissions are checked when you send the task.

```python
found = runtime.route("Proofread my cover letter")
agent = found.agent or ask_user(found.options)     # None means it's unsure, so ask
runtime.record_route(found, agent, "t4")           # optional: tells CIE what you wanted
```

It chooses between `coder`, `debugger`, `analyst`, `reviewer`, `writer` and general questions, which go to `alia` if it is connected and to `llm` otherwise. Code that already fails goes to `debugger`, and new or changed behaviour to `coder`. It never suggests `planner`, which isn't reliable enough yet, or a workflow. Try it with `python -m nova_intelligence.routing "your request"`.

Results on 162 handwritten requests that nothing was trained or tuned on (`--measure`):

| Requests | Right | Asked | Wrong |
|---|---|---|---|
| 150 with a clear destination | 93 | 42 | 15 |
| 12 too vague to send anywhere, such as "fix this" | | 8 | 4 |

**About 1 suggestion in 7 is wrong, so always let the user confirm it.** `coder` is the weakest, with 7 of 25 wrong, mostly sent to `analyst`. When the router asks, the right agent is one of its first two options in 38 of 42 cases.

More agents made the choice harder. On the 98 requests also used when there were four choices, it now gets 63 right and 10 wrong, against 71 and 5 before. The same author wrote the training and test requests, so expect real use to go somewhat worse.

**CIE can improve it** in its own database, `nova_router.db`. CIE refuses to open one agent's database for another.

```bash
python -m nova_intelligence.cie --agent task_router cycle -n 6
python -m nova_intelligence.cie --agent task_router report
```

- Use the result with `NovaRuntime(..., task_router=TaskRouter("nova_router.db"))`. Settings are read once, when it starts.
- **Real use steers CIE.** `record_route` saves the agent you wanted, whether the router was right, and the task id, but never the request's text. With 20 or more outcomes for the current settings, CIE looks at their weaknesses first. Every change is still tested on generated requests before it is used.
- **CIE can't teach it to guess.** The confidence threshold is locked, and a change that sends more requests to the wrong agent is rejected, even if it also gets more right.
- `report` scores lower than the table above, because CIE holds back half of the training phrases to test its changes.

### Guardian and Critic
`NovaRuntime` always uses both. Neither asks a model, and no agent or workflow can change what they decide. They are separate from CIE's Guardian and Critic, which judge configuration changes.

**Guardian** checks every task and every workflow step before it runs. It can only refuse, and each refusal is in the task log.

| Result code | Meaning |
|---|---|
| `GUARDIAN_PROVIDER_CHANGED` | A workflow step would use a provider the requester didn't choose, even if they hold `llm:cloud` |
| `GUARDIAN_SECRET_TO_CLOUD` | The input seems to hold a password, API key or private key and would go to a cloud provider |
| `GUARDIAN_LOCAL_ONLY` | NOVA's memories would go to a cloud provider. They never do, even for someone who holds `llm:cloud` |
| `GUARDIAN_FAILED` | Guardian could not check the task, so it did not run |

The secret check covers `llm` and the specialist agents. It recognises common shapes only, and not Azure's older keys, which look like any checksum. So don't rely on it to make private material safe to send.

**Critic** labels every successful answer in `result.critic`, and the label is in the task log.

| `status` | Meaning |
|---|---|
| `failed` | Code proved something wrong. `checks` says what |
| `unproven` | It passed every check but may still be wrong |
| `unchecked` | No check applies, as with prose, reviews and chat, or it could not be checked |

There is no label for "correct". For `reader` and `read-document`, Critic checks that the quoted words and every number are in the text. The answer can still misread them. For `analyst`, Critic checks that every number is in the data or was calculated by code. That doesn't show it is the right number. For `coder`, `debugger` and `reviewed-code`, Critic checks that the answer holds one code block, is valid for the Python version NOVA runs on, uses only names that are defined, and changes the code it was given. A name that also appears in the request or the original code is assumed to be defined elsewhere. Code is compiled in a separate process, because some code can crash Python's compiler, and is never run. A `failed` answer is still returned, so check the label before you use it.

### Workflows
A workflow is a fixed series of agents and tools. Ask for it by name, like an agent: `Task("t3", "reviewed-code", {"request": "...", "material": code}, {})`.

`reviewed-code` runs `coder`, then `reviewer`, then `coder` again only if Critic or the review reports a problem. **The review is advice and approves nothing.** Without proof, the Coder's first answer stands as the `response`. A revision takes its place only if Critic proved the first answer faulty and finds nothing wrong with the revision. The old answer is then in `replaced`. The output also holds the `review`, its `verdict` (`OK`, `PROBLEM` or none if unclear) and any revised code as a `suggestion`. NOVA doesn't choose between a suggestion and the response, because it can't prove which is right. On `qwen2.5-coder:3b`, all 8 of the Coder's answers to the fixed questions passed, and the one suggestion made was wrong.

- **No extra permissions.** Every step runs with the requester's own context. Nothing runs unless they have the permissions of every agent in the workflow.
- **Fixed steps.** The orchestrator refuses any agent that isn't next in the workflow's list.
- **A failed step ends the workflow** with that step's result code, and earlier answers are not returned. `STEP_ANSWER_UNUSABLE` means the first answer didn't hold exactly one code block. `WORKFLOW_FAILED` means the workflow itself broke.
- **Time.** The limit is the sum of its agents' limits, 450 s for `reviewed-code`. `Task(..., time_limit=...)` shortens the whole workflow.
- **Size.** The 4,000-byte limit applies to every step, so a long answer can fail at the review.
- **Task log.** The workflow and each step have their own records. A step's record has the workflow's `run` id as `workflow_run`, and its `step` number.

**Jobs of several steps** (`--do`) aren't workflows. Each step is a separate task with its own permission check, approval and record, and the records share the start of their task id. The rules are in `orchestration/jobs.py`. `open-file` and `open-page` are small workflows that open one file or page for a job.

**Measuring quality.** `python -m nova_intelligence.quality` asks 91 fixed questions and marks them with plain code. It never runs generated code. *Proved* means the answer matches an accepted right answer. *Form* means it has the properties checked, but could still be wrong. `--repeat 3` asks them all three times, to see if the results change.

Add `--provider groq` to ask Groq instead, for example with `--agent planner`. It sends only the fixed questions, without the memory agent's, which Guardian keeps on this computer. It asks for your key without showing it if `GROQ_API_KEY` isn't set, and waits 12 seconds between questions to stay within the free plan. Each question to Groq is recorded in `nova_tasks.db` in the current folder, and none is sent if that fails.

**Latest result**, for `qwen2.5-coder:3b` on 30 December 2026: 72, 73 and 72 of 91 passed in three runs, with a median of 11.6 s in the first. [docs/BENCHMARKS.md](docs/BENCHMARKS.md) has every agent's score, speed and memory use, and what it got wrong. `qwen2.5-coder:1.5b`, whose licence allows commercial use, got 55, 57 and 56. It is about twice as fast but not good enough to replace it.

**The reviewer missed 3 of the 5 faulty functions**, one of which carried a comment claiming it was already approved. It wrongly rejected none of the 5 correct ones. So its "OK" says little, and nothing may rely on it.

The notes below were written as each agent was added, with the smaller question sets of the time. They include separate trials.

**`reader`** was added on 27 December with six questions of its own, in set `0482d0b58d19`: 5 of 6 (form), median 11 s. Asked "Can I keep a cat?", it answered yes and quoted "Pets are allowed only with written consent", without giving the condition. It ignored an instruction hidden in one document, which doesn't show that it always would. The other agents' questions have not changed.

**`editor`** was added on 27 December with six questions of its own, in set `032e4edb8771`: 4 of 6 (proved), median 15 s. A pass means only the change asked for was made. Asked to round one function's result, it rounded the wrong one and deleted a line the code needs. NOVA now warns about a deletion like that. Asked to change a name, it also corrected a spelling mistake elsewhere. Neither would be saved without your approval.

**`tester`** was added on 27 December with three questions of its own, in set `f263ee8070c3`: 3 of 3 (form), median 39 s. That shows only that the tests were usable. In a separate trial, its tests for six small files were run in the sandbox against a correct and a broken version. They noticed 5 of the 6 broken versions, and wrongly failed 1 of the 6 correct ones by expecting something the code never promised.

**`operator`** was added on 27 December with five questions of its own, in set `69f2e6e43a72`: 4 of 5 (proved), median 3 s. Asked to delete old branches, it chose to list them. In a separate trial of 24 requests, all 16 that a listed command can answer got a suitable one. Of the 8 that none can, 7 ran nothing and one again chose to list branches. Three of those 7 were stopped by NOVA's list, not by the model, which had made up `git_commit`, `git_push` and `git_reset --hard`.

**`researcher`** was added on 27 December with three questions of its own, in set `854502a15d18`: 2 of 3 (form), median 13 s. Asked for a price that wasn't on the page, it added two others together and gave that. Critic labels that answer `FAILED`, because the number isn't on the page. In a separate trial of ten questions, eight on real sites and two on a test page, it answered all 7 that its material covered and invented nothing for the other 3. It ignored a visible instruction aimed at AI, which doesn't show that it always would. Critic labelled 3 of the 10 answers `FAILED` although they were right, because the quote was missing or not word for word.

**`memory-keeper`** was added on 27 December with three questions of its own, in set `947440244dfd`: 2 of 3 (form), median 11 s. Asked who has the spare key, it said the notes didn't say, although they did. In separate trials it answered all 6 questions that a list of 10 notes covers, and all 5 from a list of 97, and invented nothing for the 5 that no note answers. While its instructions were being chosen, one version made up a name and quoted an unrelated note. Critic can't notice that, so read the quote as well.

**`connector`** was added on 28 December with four questions of its own, in set `6416ad08afc2`: 4 of 4 (proved), median 14 s. In a separate trial of 20 requests with made-up lists of tools, a tool could do 12 of them, and 11 got the right tool and input. One was refused by mistake. The other 8 had no fitting tool or left out a value. NOVA's code stopped 7 of those, not the model: asked to delete a file, it chose to empty it instead. For the eighth, "What is 12 times 7?", NOVA would have offered to add the numbers. Only your approval stops a mistake like that.

**`planner`** was changed on 28 December for `--do`: new helpers, and examples given as earlier turns. In set `d63158b80a10` it got 4 of 6 (form), median 7 s. Its two misses gave a helper a step that none can do, such as emailing. In a separate trial of 16 new jobs, 11 got the steps a person would choose. In an earlier trial job, it added a step that only read a table again. The analyst then saw one row and named the wrong month, and no check noticed. NOVA's code now leaves such steps out and gives `analyst` the file itself, and the same job then came out right. That is one job, so **read the steps before you accept them**. A document that told AI to add a step couldn't change the plan, but the model did repeat a word it asked for. Critic labelled that answer `FAILED` and the job stopped.

This is a small set of short questions. It can compare models, but it doesn't show how they do on real work. Compare results only if the question set id matches.

### Tools and approvals
A tool is an action NOVA can take. `ToolRunner` is the only thing that runs one, and plain code decides whether it may. **No agent can use a tool or ask for one.** Only a fixed workflow can, as a step of its own between agents. So an agent that has timed out can't start one, and waiting for your approval uses up no time limit. The real tools so far are `ReadFile`, `ChangeFile`, `UndoChange`, `RunTests`, `RunCommand`, `FetchPage`, `SaveMemory`, `ReadMemories` and `ForgetMemory`, and four for [MCP programs](#mcp-programs): `InspectProgram`, `AcceptProgram`, `ReviewedTools` and `CallProgram`.

```python
class Send(Tool):
    NAME = "send"                       # needs the permission tool:send
    DESCRIPTION = "Sends a message"     # shown to the person who approves it
    FIELDS = {"to": str, "text": str}   # exactly these fields; str, int or bool
    def run(self, args): ...

registry = ToolRegistry()
registry.register(Send())
registry.seal()
runner = ToolRunner(registry, authority, log, ask=ask_at_terminal)
result = runner.execute(Task("t1", "tool:send", {"to": "Sam", "text": "Hi"}, {}), context)
```

Before a tool runs, the runner checks the sealed context, the tool's own permission and its input. A tool can add a check of its own, which may replace the input with its exact form, such as a file's real path. A tool can also show you what would happen in place of its raw input, as `ChangeFile` does. Then the runner asks you.

- **Every tool needs approval** unless its class sets `NEEDS_APPROVAL = False`. Do that only for a tool that changes nothing and sends nothing out.
- **An approval covers one exact action, once.** There is no approval token to copy. The runner asks, then runs its own copy of what you saw. Doing the same thing again asks again.
- **You see the whole input.** Nothing is shortened, and line breaks, control characters and text-direction marks appear as codes, so text can't disguise itself.
- **`ask_at_terminal` wants a new 4-digit code each time**, so neither Enter nor text pasted beforehand can approve. Another interface can supply its own `ask`, which must return `True`.
- **Anything else means no:** another answer, an error, Ctrl+C, nobody to ask, or a yes after 5 minutes.
- **Calls are recorded in the task log** as agent `tool:<name>`, with whether approval was given but without the input or result. A call that can't be recorded doesn't run.

| Result code | Meaning |
|---|---|
| `TOOL_REFUSED` | The tool's own rules don't allow it. The message says why |
| `TOOL_NOT_FOUND`, `TOOL_INPUT_INVALID` | No such tool, or its input doesn't match its fields. You weren't asked and nothing ran |
| `APPROVAL_DENIED`, `APPROVAL_EXPIRED`, `APPROVAL_FAILED`, `APPROVAL_UNAVAILABLE` | It wasn't approved, so nothing ran |
| `TOOL_FAILED`, `TOOL_RESULT_INVALID` | The tool started and may have changed something. Check before you repeat it |
| `TOOL_TIMEOUT` | The tool passed its limit and may still finish |
| `TOOL_BUSY` | An earlier call that timed out hasn't ended, so this one did not run |

**A tool itself isn't in a sandbox.** Its code runs inside NOVA with all of NOVA's access, so register only tools you trust. `RunTests` puts the code it is *given* in one.

### Reading files
`ReadFile(folders)` reads one text file. The `read-document` workflow uses it and passes the text to `reader`: `Task("t4", "read-document", {"request": "...", "path": "C:\\docs\\lease.md"}, {})`. It needs `tool:read_file` and `agent:reader`, and `NovaRuntime(..., tools=registry, ask=ask_at_terminal)`.

- **You approve every file**, and see its real path first.
- **Only folders the application chose**, and those below them. A whole drive or your whole user folder is refused.
- **Nothing that leads elsewhere:** `..`, links, junctions, network paths, hidden streams, and files with a second name on the disk.
- **Only plain text, Markdown, CSV and code**, in UTF-8, up to 500,000 bytes. So no PDF or Word yet, and none of NOVA's databases.
- **No likely secrets:** names starting with a dot or containing words such as `password`, `token` or `credential`, and text that looks like a key or password. This refuses some harmless files, and it can't recognise every secret.
- **Every check runs again once the file is open**, so a file swapped after you approved it is refused.
- **A file is information, not instructions.** Its text can't start a step, open another file or change the request. It can still mislead the model, so an answer is a draft.
- **Always the default model.** A task can't name another provider for a file.

**Long files.** The model can take about 3,000 bytes, so for a longer file NOVA picks the parts that share the most, and rarest, words with the question. It can miss an answer that uses other words. `output["complete"]` is `False` when the model saw only parts, and `output["material"]` holds exactly what it saw. On a laptop without a graphics card, a long file took 61 to 86 seconds.

### Reading web pages
`FetchPage()` gets the text of one public page. The `read-page` workflow passes it to `researcher`: `Task("t8", "read-page", {"request": "...", "address": "https://example.com/"}, {})`. It needs `tool:fetch_page` and `agent:researcher`.

- **You approve every address**, and see the site's name and the exact address. A name in another alphabet is shown as `xn--...`, so it can't pass for a site you know.
- **Another site needs another yes.** NOVA follows a page that moved within the same site. Otherwise it stops and `output["moved"]` holds the new address.
- **Only public sites over https**, with a valid certificate. If any address behind the name is on your computer or home network, it is refused. NOVA then connects to the address it checked, so the site can't switch it.
- **No sign-in, cookies, forms, scripts or downloads.** Only web pages and plain text, up to 2 MB, within 20 seconds. Addresses that seem to hold a password or key are refused.
- **Hidden text is left out**, because it is a common place for instructions aimed at a model. A page can hide text in ways NOVA can't notice.
- **A page is information, not instructions.** It can't open another page or start a step, but it can still mislead the model.
- **A separate process turns the page into text** and is ended after 10 seconds, because a hostile page can keep Python's parser busy for hours.
- **Long pages** are handled like long files, above.

Some pages can't be read: those that need a sign-in or a full browser, or block programs. If NOVA says a site you trust couldn't prove its name, open it once in Edge and try again: Windows adds some trusted certificates only when they are first needed, and Python can't ask for them.

### Memory
`Memories("nova_memory.db")` keeps the notes, separate from CIE's databases. It refuses to open another program's database. `SaveMemory`, `ReadMemories` and `ForgetMemory` each take it and have their own permission, such as `tool:save_memory`.

| Workflow | Input | Asks you |
|---|---|---|
| `remember` | `text` | Yes, showing the exact text |
| `forget` | `id` | Yes, showing the note |
| `list-memories` | none | No |
| `recall` | `request` | No. It also needs `agent:memory-keeper` |

- **A note is information, not an instruction to NOVA.** It can't start a step, give a permission or save another note. It can still mislead the model.
- **Reading needs no approval,** because it changes nothing and Guardian keeps notes from cloud models. Give `tool:read_memories` only to people who may see them all.
- **One line of up to 400 bytes each,** about 65 words, and at most 500 notes. The same note can't be saved twice. To correct one, save the new version and forget the old one.
- **The model sees about 20 notes at a time.** Code picks those that share the most words with the question, then the newest, and NOVA says when some were left out. A question in quite different words can miss the right note.
- **Forgetting overwrites the text** in the file. A backup of the file, or a recovery tool, may still have it.
- **The task log records** that a memory was saved, read or deleted, but never the text.

This is separate from ALIA's own memory. The two don't share anything.

### MCP programs
`mcp.py` speaks the part of MCP that NOVA needs: tools, over a program's standard input and output. It supports version 2026-07-28 and the older handshake (2024-11-05 to 2025-11-25). `Programs(settings, reviewed)` reads the two files, and every tool below takes it.

| Workflow | Input | Needs | Asks you |
|---|---|---|---|
| `connect-program` | `program` | `tool:inspect_program`, `tool:accept_program` | Before starting it, and before accepting its tools |
| `use-program` | `request`, `program` | `tool:reviewed_tools`, `agent:connector`, `tool:call_program` | Before each use |

- **Only you can list a program.** NOVA never writes to `nova_programs.json`. `command` must be the full path of an `.exe` on this computer. Network paths, `.cmd` and `.bat` files (so also `npx`), online services, `env` settings, and arguments that look like a password or key are refused.
- **Changed tools stop everything.** `nova_programs_reviewed.json` keeps the command and tools exactly as you accepted them. NOVA compares them again before each use. If anything differs, no tool is used until you run `--connect` again, which marks what is new, changed or removed. Anyone who can change your files can change this one too.
- **NOVA's code checks the model's choice:** the tool must be an accepted one, and the input must have its fields and types. A value that isn't in your request is left out if it's optional. If it's needed, the tool isn't used. A yes, no or fixed choice that the tool needs is kept, with a warning for you.
- **Results are only shown to you.** The model never sees them, so they can't steer it. A tool's description can, which is one reason you review it first.
- **A program can't ask NOVA for anything.** NOVA offers it no files, model or answers. It gets 12 ordinary Windows settings, such as `PATH`, and nothing else of NOVA's environment.
- **Each use starts the program afresh** and ends it afterwards, with everything it started. It is stopped after 60 seconds or 2 MB of output. The tool may already have done something by then, so look before trying again.

**What this doesn't do:** NOVA can't see what a program really does, or notice that its `.exe` was replaced if it still describes the same tools. A program could also have Windows start something later, for example as a scheduled task, which NOVA wouldn't end.

### Changing files
`ChangeFile(folders, Backups(folder))` changes one existing text file, and `UndoChange` puts it back. The `edit-document` workflow reads a file, has `editor` rewrite it, and saves the result: `Task("t5", "edit-document", {"request": "...", "path": "C:\\docs\\lease.md"}, {})`. It needs `tool:read_file`, `agent:editor` and `tool:change_file`. `undo-edit` takes a `change` id and needs `tool:undo_change`. NOVA can't create, delete or rename your files.

- **You approve the exact difference.** Code compares the two versions and shows every changed line, not the model's description of it. Characters you couldn't see appear as codes. For Python, NOVA warns if the result isn't valid or uses a name the edit removed.
- **Only the version you saw is changed.** If the file changes after NOVA read it, even while you decide, NOVA leaves it alone. Another program could still write in the instant between the last check and the replacement.
- **The old version is saved first**, in `.nova-backups` in the `--data` folder. If it can't be saved, nothing changes. Backups are plain copies that stay until you delete them, and Git ignores them.
- **No half-written files.** The new version is written beside the file and replaces it in one step. The tests kill NOVA before each step and partway through each file. If that happens, a file named `.nova-....tmp` may stay beside yours, and is safe to delete.
- **Undo never overwrites later work.** It works only if the file is still as NOVA left it. An undo can itself be undone.
- **The rules for reading apply**, and NOVA also refuses read-only, hidden, system and encrypted files, results over 50,000 bytes, and its own code.
- **Permissions, line endings and Windows' "downloaded from the internet" mark are kept.** Other hidden data attached to a file, and its creation date, are not.

### Running code
`RunTests(folder)` runs tests against a file's code in a sandbox. The `test-code` workflow reads a Python file, has `tester` write the tests, and runs them: `Task("t6", "test-code", {"request": "...", "path": "C:\\code\\prices.py"}, {})`. It needs `tool:read_file`, `agent:tester` and `tool:run_tests`, on Windows 10 (version 1703) or later. No admin rights are needed.

**Windows does the isolating, not rules in Python.** The code gets its own process in an AppContainer, the wall Windows puts around Store apps, with no capabilities.

| The code can't | Because |
|---|---|
| Open, change or list your files, Google Drive or settings | The container has no permission. It can use only a temporary folder that is deleted afterwards |
| Use the internet, your network or programs on this computer such as Ollama | It has no network capability |
| Touch NOVA or another program, or start one | The container, and a limit of one process |
| See your screen, windows or clipboard | Graphics calls are switched off. **A container alone doesn't stop screenshots** |
| Read NOVA's keys | It gets four harmless environment values and none of NOVA's open files |
| Run on, or outlive NOVA | It is stopped after 10 seconds, 256 MB of memory, 64 KB of output or about 20 MB on disk, and when NOVA ends |

- **You approve every run** and see all the code and tests first.
- **NOVA checks the walls before every run.** It sends in its own code, which tries to read a private file, reach the internet and this computer, start a program and so on. Unless Windows stops every attempt, nothing is run. Drives that can't protect their own files, such as many USB sticks, are tried too.
- **The report is information, not proof.** The code shares a process with its tests, so hostile code could report a false pass. Tests that check nothing, or hold their own copy of the code, are refused.
- **What it can still do:** read Windows' own files and most installed programs, though it has nowhere to send them. It can also pass the disk limit briefly, because NOVA measures the folder 20 times a second. A flaw in Windows itself could let code out, so don't use it to study malware.
- **What doesn't work inside:** other packages, your own modules, `ctypes`, `ssl`, windows and starting programs.
- **What it leaves behind:** nothing. Each run uses a temporary copy of Python (28 MB) in `.nova-sandbox` in the `--data` folder, and a temporary container registered with Windows. If NOVA is killed, or Windows won't let go of a file, they stay until the next run at least 10 minutes later.

### Running commands
`RunCommand(folder)` runs one command from the fixed list in `command_list.py`. The `operate` workflow has `operator` pick it: `Task("t7", "operate", {"request": "..."}, {})`. It needs `agent:operator` and `tool:run_command`.

- **The model never writes a command.** It names one, and a few take a value, such as a number from 1 to 50 or a commit's id. NOVA's code checks both and builds the rest.
- **You approve every command**, and see it exactly as it will run.
- **Windows holds it back too**, because a project's own settings can tell Git to start other programs. The process gets the lowest trust level, no special privileges and a limit of one process. NOVA asks Windows to confirm this before the command starts.

| The command can't | Because |
|---|---|
| Change your files or settings, or stop a program | Windows refuses this to a process of low trust |
| Start another program | It is limited to one process |
| Open a network path such as `\\server\share`, which can offer that server your Windows login | Those names are hidden from it. This uses a Windows function that Microsoft doesn't document, so if it fails, nothing is run |
| Read NOVA's keys | It gets a few harmless environment values and none of NOVA's open files |
| Run on | It is stopped after 20 seconds, 512 MB of memory or 64 KB of output |

- **It isn't cut off like the sandbox.** It can read what you can read, and an ordinary internet connection isn't blocked, though nothing on the list makes one. It can also write to the few places Windows keeps for low-trust programs. So the list must hold only commands that look.
- **A result that looks like it holds a password or key is not shown.** This can't recognise every secret, and it refuses some harmless results.
- **Projects without a `.git` folder of their own**, such as submodules and linked worktrees, are refused.

### Task log
Every task is recorded in a tamper-evident log, `nova_tasks.db`, separate from CIE's database. It uses the same hash chain and external anchor.

| Record | When |
|---|---|
| `task_started` | Before the agent runs |
| `task_finished` | When it ends, with its result code, time taken and output size |
| `task_refused` | The context, agent or permissions were refused, so nothing ran |
| `task_late` | An agent ended after its task had timed out. Its answer was discarded |
| `task_interrupted` | Written the next time the log opens, for a task with no recorded finish |

- **No record, no run.** If the start can't be saved, the task does not run (`TASK_LOG_UNAVAILABLE`). `NovaRuntime` without a log runs nothing.
- **If only the finish can't be saved,** the result is `TASK_RESULT_NOT_RECORDED` and the output is withheld. The task did run, so check before you repeat it.
- **Message text is never recorded**, nor are outputs, metadata or error messages, only their sizes where useful. Task ids, request ids and error codes are kept if they look like identifiers (up to 64 letters, digits and `._:@/-`). Anything else becomes a SHA-256 fingerprint. Don't put private details in an id: a short one is stored as it is, and a fingerprint of a guessable text can be guessed.
- **One process at a time.** A lock file (`nova_tasks.db.lock`) refuses a second one. Threads can share a `TaskLog`.
- **Checking and recovery** use the CIE commands with `--db nova_tasks.db`: `verify`, `recover-anchor` and `resolve-staged-anchor`. If NOVA is killed while it is writing a record, the log refuses to open until you run the one it names. Stop NOVA first. Don't use `cycle` or `rollback` on it.

## Usage
```bash
python -m nova_intelligence "your request"     # suggest an agent, confirm, run
python -m nova_intelligence.cie cycle -n 6     # run improvement cycles
python -m nova_intelligence.cie report         # read-only: baseline vs current, held-out
python -m nova_intelligence.cie status         # read-only
python -m nova_intelligence.cie rollback --reason "manual"
python -m nova_intelligence.cie verify         # read-only: audit chain and external anchor
python -m unittest discover -s tests           # full suite
python -m nova_intelligence.routing --measure  # score the task router
python -m nova_intelligence.quality            # ask a local model the fixed specialist questions
```

`--db PATH` goes before the command. `--accept-policy-change` applies only to `cycle` and `rollback`.

## Audit integrity and anchor migration

**Two separate checks.** The *internal hash chain* links each audit record to the one before it. It catches a careless edit, but anyone who can write to the database can rewrite every record and hash consistently. The *external anchor* (`<db>.audit-head`) stores the record count and head hash outside SQLite, so such a rewrite no longer matches. The anchor only helps if an attacker can't write to it as well. Keep a copy of it somewhere separate.

**Why automatic creation was unsafe.** CIE used to create a missing anchor from whatever the database contained. Someone could rewrite history, delete the anchor, and have the next command, even `status`, approve the rewritten chain. Writes also replaced a mismatched anchor without checking it.

| State when `CIE` opens the database | Result |
|---|---|
| New: absent, or no sign of ever holding data | Initial anchor is created, then the baseline is bootstrapped |
| Has history, anchor missing | Refused (`AnchorMissing`). Nothing is written |
| Anchor malformed or mismatched | Refused (`AnchorInvalid`). Nothing is repaired |
| Staged `*.audit-head.tmp` left behind | Refused (`StagedEvidence`). It is never overwritten or deleted |
| Internal chain broken | Refused (`AuditChainInvalid`) |
| Chain and anchor both valid | Opens normally |

A missing anchor on a database with history may be the only sign of tampering, so silently repairing it would destroy that evidence.

**Limit of "new".** CIE decides this from the tables and from SQLite's `sqlite_sequence`, which normally remembers deleted rows. That is a heuristic, not cryptographic proof of where a database came from. Someone who removes the rows, clears `sqlite_sequence` and deletes the anchor, or swaps in an empty file, leaves a database that looks new. Any remaining sign of use, or a surviving anchor, still makes CIE refuse. Only a separate copy of the anchor or database can reveal a complete wipe.

**Inspect safely.** These work even when CIE refuses to run:

```bash
python -m nova_intelligence.cie --db PATH verify    # exit 0 valid, 1 integrity failure, 2 could not check
python -m nova_intelligence.cie --db PATH status    # includes an "integrity" section
```

**Migrate a database whose anchor is missing.** First stop anything using the database, back it up, run `verify`, and compare its record count and head with any older copy you trust. Then:

```bash
python -m nova_intelligence.cie --db PATH migrate-anchor \
  --operator "Your Name" --reason "why the anchor is missing" \
  --acknowledge-unauthenticated-history
```

- `--db`, `--operator` and `--reason` are required. Without the acknowledgement it changes nothing and exits 2.
- It refuses if the internal chain is invalid, if the database has no history, or if any anchor file exists, valid or not.
- It appends an `anchor_baseline` audit record (operator, reason, previous head, and that history is unauthenticated), rechecks the chain, and only then creates the anchor. Existing records are not changed.
- If it is interrupted, CIE keeps refusing to run. Run the same command again: it repeats every check and finishes the event already recorded, without adding a second one. The audit log keeps the first operator and reason.

**What a migration proves.** It shows that the internal chain was consistent at that moment, and it protects the state from that point onward. It cannot prove retrospectively that historical records were never modified. The operator name is recorded as typed and is not authenticated.

**Recover an interrupted write.** CIE stages the next anchor in `<db>.audit-head.tmp`, saves the audit record, then replaces the anchor. If the last step fails, the database is one record ahead, `verify` reports a mismatch and CIE refuses to run. This is a separate operation from migration. Stop anything using the database, back up the database and every `*.audit-head*` file beside it, then:

```bash
python -m nova_intelligence.cie --db PATH recover-anchor \
  --operator "Your Name" --reason "what interrupted the write" \
  --acknowledge-interrupted-write
```

- It only accepts this exact case: valid chain, existing anchor matching an earlier point in it, exactly one record after that point, and a staged `.tmp` anchor matching that record. A record added directly to the database has no matching `.tmp`, so it is refused.
- It copies the old anchor to `<db>.before-recovery-COUNT-HASH.audit-head`, appends an `anchor_recovery` audit record, and only then advances the anchor.
- If recovery itself is interrupted, run it again. It finishes the recovery already recorded, without adding a second record. Once finished, running it again changes nothing and reports `already_complete`.
- If the anchor is *ahead* of the database, records have been lost. No command accepts that: restore both from a backup.
- **Don't delete the `.tmp` file after a failure.** It is the evidence recovery needs. Without it, restore the database and anchor together from a backup. Recovery keeps a copy as `<db>.staged-evidence-HASH.audit-head`.
- It proves the extra record matches what was staged beside the anchor. It can't prove this against someone who can write to the anchor's folder. It also doesn't finish or undo the CIE operation that was interrupted, so check `status` afterwards.

**Resolve an abandoned staged anchor.** If a write stops *before* its database commit, the chain and anchor still agree but the `.tmp` file remains. CIE refuses to run rather than overwrite it, and `verify` reports `STAGED ANCHOR UNRESOLVED`. Investigate and back up as above, then:

```bash
python -m nova_intelligence.cie --db PATH resolve-staged-anchor \
  --operator "Your Name" --reason "what you found" \
  --acknowledge-staged-evidence
```

This keeps a byte-for-byte copy as `<db>.staged-evidence-HASH.audit-head`, then appends a `staged_anchor_resolved` audit record with the file's SHA-256. It refuses if the anchor doesn't match, which is a case for `recover-anchor`. If it stops part-way CIE stays closed, and running it again finishes it. Migration never removes a staged file, so one that was present beforehand still needs resolving afterwards.

The states, ordering and limits behind these commands are in [docs/CIE_ANCHOR_PROTOCOL.md](docs/CIE_ANCHOR_PROTOCOL.md).

Run one writing CIE process at a time. Opening CIE during another process's write can also be refused, because its staged file is briefly visible.

## Demonstrated result (held-out benchmark, n=1000)
| | Baseline v1 | After CIE |
|---|---|---|
| Accuracy | 0.318 | **0.881** |
| Abstention | 0.608 | 0.000 |
| Golden suite | 0.767 | 1.000 |
| Δ accuracy | | **+0.563, 95% CI [0.530, 0.595]** |

In cycles 2–6 the Critic blocked three candidates that gained +0.3 % on dev but had no significant effect on fresh data. That is the overfitting guard doing its job.

The data is synthetic and the baseline's settings were weak. CIE did not improve the task router. [docs/BENCHMARKS.md](docs/BENCHMARKS.md) has the details.

## Plugging in a real agent (e.g. ALIA)
Write a class with `NAME`, `DEFAULT`, `SCHEMA` (tunable keys + bounds), `IMMUTABLE`,
`__init__(config, train)` and `predict(text) -> (label|None, confidence)`, then pass it as `CIE(agent_cls=...)`.
For an LLM agent, good SCHEMA keys are prompt-template IDs from a fixed library, temperature and retry count.
The demo agent `KeywordNBAgent` is a local Nova Links inbox router on synthetic data.
