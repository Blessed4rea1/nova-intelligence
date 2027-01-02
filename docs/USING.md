# Using NOVA

Every command, and the dashboard. Run them in the project folder. [Installation](INSTALL.md) comes first.

## Ask a question
```bash
python -m nova_intelligence "Which month had the highest sales?" --file sales.csv
```

NOVA suggests an agent, waits for you, runs the task on the local Ollama model, and shows the answer with Critic's label.

- **Nothing runs until you confirm.** Type `y`, another agent's name, or `q`. Enter alone does nothing, so the rest of a pasted request can't confirm by accident. When NOVA can't tell which agent fits, you must name one.
- **It can use** `coder`, `debugger`, `analyst`, `reviewer`, `writer` and `llm` for general questions, and Document Reader with [`--read`](#ask-about-a-document). `planner` is used only by `--do`. Without [`--mode`](#use-your-own-azure-model) it can't use a cloud model. It can't use `reviewed-code` or, except with `--alia`, ALIA. Only `--edit` and `--undo` can change a file, only `--test` runs code, in a sandbox, and `--operate` runs only listed commands that look. Only `--web` uses the internet, and only `--recall` uses what NOVA remembers. `--do` can do both, in steps you accept. The exception is `--use`: it runs a program you listed, which can do more than NOVA itself can.
- **One retry, and only if the request never fully reached the model**, for example because Ollama is still starting. After a timeout or a connection lost part-way, the first attempt may still be running, so NOVA doesn't repeat it.
- **It keeps two databases**, and a third if you use its [memory](#give-nova-a-memory), in the current folder, or in `--data FOLDER`: the task log, `nova_tasks.db`, and the router's own CIE database, `nova_router.db`, created on first use. CIE is told which agent you chose. Neither of these two holds your request, file or answer.
- `--model NAME` picks another model Ollama has. It must run on this computer. Ollama can also offer models that run on its own servers. NOVA asks Ollama about the model before every request, and sends nothing to one of those (`PROVIDER_NOT_LOCAL`).
- `--status` shows whether the model is ready and how its last 50 tasks went. It starts nothing and sends Ollama only the model's name.
- The request and file together can be at most 4,000 bytes, or 1,500 for `analyst`.
- The exit code is 0 for an answer, 1 if there was none or you cancelled, and 2 if NOVA could not start. An answer that Critic labels `FAILED` still exits with 0.

## Ask about a document
```bash
python -m nova_intelligence "How much notice must I give?" --read C:\Users\you\Documents\lease.md --folder C:\Users\you\Documents
```

NOVA shows the file's real path and opens it only after you type the 4-digit code. The answer quotes the line it came from. `--read` looks only in the current folder, or in each `--folder` you give. Unlike `--file`, it isn't limited to 4,000 bytes. See [Reading files](API.md#reading-files) for what it refuses.

## Change a document
```bash
python -m nova_intelligence "Change the rent to 660 pounds" --edit C:\Users\you\Documents\lease.md --folder C:\Users\you\Documents
python -m nova_intelligence --undo --folder C:\Users\you\Documents
```

NOVA asks twice, with a new code each time: to read the file, then to change it. The second question shows every removed (`-`) and added (`+`) line. **Read those lines before you type the code**, because the model sometimes changes something you didn't ask for. The file and request together can be at most 1,500 bytes, about 25 lines, and an edit can take a minute and a half.

`--undo` puts back the newest change, after showing you the difference and asking. To choose another one, add the id NOVA printed: `--undo 20261227-162042-2fbb8d`. Give the same `--data` folder as for the edit, because that is where the backups are. See [Changing files](API.md#changing-files).

## Check a project for weaknesses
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

## Test a Python file
```bash
python -m nova_intelligence --test C:\Users\you\code\prices.py --folder C:\Users\you\code
```

The model writes a few tests for the file and NOVA runs them in a sandbox, cut off from your files and the network. NOVA asks twice, with a new code each time: to read the file, then to run the code and tests, which it shows in full. Your file is never changed. Add a request in quotes to say what the code should do.

**Neither result is proof.** A pass means the code did what the model's tests expect, and they may miss the mistake. A failure means either the code or the test is wrong, so look at the line shown. The file can be at most about 1,800 bytes and must work on its own, with only Python's standard library. It can take up to two minutes. Windows only. See [Running code](API.md#running-code).

## Ask about this computer or a Git project
```bash
python -m nova_intelligence "Show the last 5 commits" --operate --folder C:\Users\you\code\project
```

The model picks one command from a short fixed list. NOVA shows you the exact command and runs it only if you type the code. You then see Git's or Windows' own output. The model never sees it, so nothing in it can steer the model.

- **Git:** changed files, exact changes, recent commits, one commit, and branches. `--folder` must be the project's top folder.
- **Windows:** free disk space, memory, the programs using most memory, the Windows version and last start, running services, and open ports.
- **Nothing on the list changes anything**, and there is no GitHub access. Asked to push, delete or stop something, NOVA has no command for it. The model may then pick a harmless one, so read what NOVA says it will show.

Windows only, with Git for Windows installed for all users. See [Running commands](API.md#running-commands).

## Ask about a web page
```bash
python -m nova_intelligence "When was Python 3.13.0 released?" --web https://www.python.org/downloads/release/python-3130/
```

NOVA shows the exact address and opens that one page only after you type the code. Researcher answers from it and quotes the words it relied on. If the page has moved to another site, NOVA asks again with a new code.

- **You choose the page.** There is no web search, and the model can't choose an address or follow a link.
- **The site sees** your internet address and which page you opened, as with a browser, but not your question.
- **The page may be wrong**, so the answer is a draft. Expect about a minute on a computer without a graphics card.

See [Reading web pages](API.md#reading-web-pages) for what it refuses.

## Give NOVA a memory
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

See [Memory](API.md#memory) for its limits.

## Use an MCP program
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

Windows only. NOVA has been tested with a small program of its own, not yet with one made by someone else. See [MCP programs](API.md#mcp-programs) for the limits.

## Do a job of several steps
```bash
python -m nova_intelligence --do "Read sales.csv, find the worst month and write a short memo about it"
```

NOVA suggests the steps, waits for you, then runs them one at a time and shows every result.

- **Nothing runs until you accept the whole list.** Type `y`, `e` to type your own steps, or `q`. Check the list first: the local model often picks a wrong helper or leaves something out (see [the results](BENCHMARKS.md#earlier-trials)). If its plan can't be used, NOVA asks you for the steps.
- **Your own steps** look like `analyst: find the worst month`. The helpers are `read` (a file), `web` (a page), `notes` (what NOVA remembers), `reader`, `analyst`, `writer`, `coder`, `debugger` and `reviewer`. `reader` and `analyst` get the opened files and pages themselves. The others get everything not used so far. The list shows which steps each one uses. To choose, end the step with `(uses 1, 3)`.
- **Steps only look and write answers.** None can change a file, save a note, send anything, or run code, a command or an MCP program.
- **You still approve each file and page** as it is opened. Accepting the list doesn't do that.
- **Files and pages come from your own words.** NOVA's code finds them in your request. The model can't add one, and nothing in a file, page or answer can change the steps. Put a file name with spaces in quotes, or write its full path.
- **The job stops** at the first step that fails or finds nothing, and when a check proves an answer wrong. Earlier answers stay on screen. Ctrl+C also stops it. It can't be continued later, because that would mean saving your text.
- **The last answer builds on the others**, so a mistake in one can carry through. Read them all. NOVA names the steps that no check applies to.
- **At most five steps**, counting each file and page. Long text is cut to the parts that share the most words with the step, and NOVA says so. Tables and code are never cut: the job stops instead.

## Talk to ALIA
```bash
python -m nova_intelligence "Suggest a name for my project" --alia C:\path\to\ALIA
```

NOVA starts the [sandbox copy of ALIA](API.md#what-the-alia-sandbox-does-and-doesnt-do), asks for its password at a hidden prompt, and passes on your questions until you press Enter alone. Then it logs out and stops ALIA. If NOVA is closed or killed, Windows ends ALIA with it.

- **It isn't your own ALIA.** The sandbox has its own database, so it doesn't know what your ALIA remembers. NOVA never opens that database.
- **Your password** is not shown, saved, logged or accepted on the command line. Set it up once with `python -m nova_intelligence.alia.live_test --alia C:\path\to\ALIA`.
- **ALIA's memory commands**, such as "Remember that…", are refused here.
- **If ALIA stops or gets stuck**, NOVA starts it again and tells you. It does not repeat your question, because ALIA may already have acted on it. If only the login expired, NOVA logs in again and sends the question, since ALIA had refused it.
- NOVA checks before every question that ALIA's model runs on this computer. The sandbox always uses `qwen2.5-coder:3b`.

[docs/ALIA_ADAPTER.md](ALIA_ADAPTER.md) describes how the two connect.

## Open the dashboard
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

The box that asks for your approval shows every changed line, the tests, the command or the program's exact input, with a new code for each. Backups, restoring and ALIA still need the commands above, and CIE's versions change only with [its own commands](CIE.md#usage).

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

- **Only this computer can open it**, unless you [allow your other devices](DEPLOYMENT.md#open-the-dashboard-from-your-other-devices), at `http://127.0.0.1:8642/`, or [another number](DEPLOYMENT.md#keep-development-testing-and-production-apart) for the other copies. The name `localhost` is refused on purpose. It fits a small window, too.
- **If NOVA says its address is taken**, another NOVA may be showing the dashboard. If not, some other program is using the address, so don't type your password there.
- **You are signed out** after 30 minutes without use, after 12 hours, or when you sign in somewhere else. After five wrong passwords you have to wait, 15 seconds at first and up to 5 minutes. Starting the dashboard again ends the wait.
- **If you forget the password**, delete `.nova\dashboard.json` in your user folder and choose a new one. That file holds only a scrambled form of it, and backups leave it out.
- **Each start, sign-in and wrong password is recorded** in `.nova\nova_tasks.db`, without the password.
- With `--data FOLDER` or `--space NAME`, it shows that folder or space, and only that one.

The sign-in keeps out websites and other Windows accounts. It doesn't keep out someone using your own Windows account, or a program running as you. See the [threat model](THREAT_MODEL.md#the-dashboard).

## Keep personal and commercial work apart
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

## Check NOVA's records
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

## Back up NOVA's data
```bash
python -m nova_intelligence --backup E:\backups --data FOLDER
python -m nova_intelligence --restore E:\backups\nova-backup-20261228-153000 --data NEW_FOLDER
```

`--backup` copies NOVA's data into a new, dated folder inside the one you name. It covers the task log, CIE, the router, memory, earlier versions of changed files, your MCP program settings, and the daily count for cloud models. You can run it while NOVA is working.

- **Each backup is tested before it counts.** NOVA restores it into a throwaway folder, checks every record, adds an entry to each log there, then deletes that folder. If anything fails, no backup is kept.
- **Records that fail `--verify` are not backed up.** Copy that folder by hand, so the evidence stays as it is.
- **Your data is only read.** A backup never replaces an older one, and you decide when to delete one.
- **It is not encrypted.** It can hold your notes and earlier versions of your files, so keep it somewhere private. Notes you delete later stay in older backups.
- **Keep one off this computer**, for example an [encrypted one](DEPLOYMENT.md#keep-encrypted-backups-off-this-computer). NOVA tells you if the backup is on the same drive as its data.

`--restore` checks each file's fingerprint, then every record, and puts them in the folder named with `--data`. That folder must not exist yet, so nothing is overwritten. NOVA goes on from the day of the backup, and anything newer is missing. Use the restored folder by giving it as `--data`.

Neither uses a model or asks for a code: you type the command and the folder yourself. ALIA's sandbox is not included, because it can be set up again. The exit code is 0 if it worked and 2 if it did not.

## Check for keys
```bash
python -m nova_intelligence.key_check
```

This looks for keys and passwords in the current Git project, with all its history and commit messages, and in NOVA's records. It shows where one is, never the key itself. `--data FOLDER` names the folder that holds the records. The test suite runs it on this repository, so a key can't be added unnoticed. It knows the common shapes of keys, so it can miss an unusual one. If it finds a real key, replace that key at once: Git still holds it after you delete it.

## Use your own Azure model
This is not ready for real use. It has been tried only with a stand-in for Azure, works only in the development copy, and sends only NOVA's own made-up test questions.

```powershell
az login
az account get-access-token --resource https://ai.azure.com --query accessToken --output tsv | Set-Clipboard
python -m nova_intelligence --cloud setup
python -m nova_intelligence --cloud status
python -m nova_intelligence "What is the capital of Estonia?" --mode azure
python -m nova_intelligence --cloud off
```

- **It costs money.** NOVA's limits are in `cloud.json`, in the `.nova` folder of your user folder. They stop only what NOVA sends, so keep Azure's own spending limit on too.
- **You see everything first.** NOVA shows the exact text, where it goes and the most it can cost. Nothing is sent unless you type the code.
- **A mode lasts for one command.** `--mode hybrid` offers Azure only to the agents you list under `hybrid` in `cloud.json`. At first that is nobody.
- **NOVA never changes model by itself.** If Azure fails, it says why and stops. Without `--mode`, nothing about Azure is even read.
- **Limits** start at $0.30 a day, $1.00 a month and 120 requests a day. NOVA refuses a limit above $2.50 a month, and warns at 50% and 80%. Days are in UTC.
- **To change the model,** make a new deployment, then change `deployment`, `model`, `retires`, the prices and `prices_checked` in `cloud.json`. NOVA warns 90 days before the model retires and refuses it from that day.
- **Going back to NOVA 0.1.1** is safe: it ignores these files. It reads `--mode azure` as `--model azure`, which asks Ollama on this computer for a model of that name.
- **You sign in for about an hour.** `az`, Microsoft's Azure command line, copies a token and `--cloud setup` asks you to paste it. NOVA encrypts it for your Windows account and refuses API keys, so you can switch keys off in Azure. Repeat the lines above when it ends. `--cloud off` deletes it sooner.
