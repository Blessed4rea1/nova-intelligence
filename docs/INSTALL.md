# Installing NOVA

NOVA runs from its project folder. It has no installer, needs no administrator rights of its own and adds nothing to Windows unless you ask it to.

## What you need

| | Needed for | Notes |
|---|---|---|
| Windows 10 version 1703 or later, or Windows 11 | Everything | Tested on Windows 10 and on GitHub's Windows. Not tested on Windows 11 at home |
| Python 3.9 or later | Everything | Tested on 3.9 and 3.13. No packages are needed |
| [Ollama](https://ollama.com) | Every answer from a model | Tested with 0.40.22 |
| About 3 GB of free memory and 2 GB of disk | The default model | No graphics card is needed, but answers take 5 to 60 seconds without one |
| [Git for Windows](https://git-scm.com), installed for all users | Getting NOVA, `--operate` and making releases | |

## Steps

1. **Get the code.** The project is private, so GitHub asks you to sign in.

   ```powershell
   git clone https://github.com/Blessed4rea1/nova-intelligence.git
   cd nova-intelligence
   ```

2. **Get the model**, about 1.9 GB. Its licence allows research, not commercial use.

   ```powershell
   ollama pull qwen2.5-coder:3b
   ```

3. **Check that NOVA is ready.** This starts nothing and sends the model nothing.

   ```powershell
   python -m nova_intelligence --status
   ```

4. **Ask something.** Type `y` when NOVA suggests an agent.

   ```powershell
   python -m nova_intelligence "Write a polite reminder about an unpaid invoice"
   ```

5. **Open the dashboard**, if you like. You choose its password the first time.

   ```powershell
   python -m nova_intelligence --dashboard
   ```

This is the `development` copy, which keeps its data in the folder you are in. For real work, set up [production](DEPLOYMENT.md).

## Check the installation

```powershell
python -m unittest discover -s tests
```

This can take half an hour on an older laptop. It needs no model or internet. A few tests are skipped if the computer lacks something they need.

## If something is wrong

| What you see | What to do |
|---|---|
| Ollama can't be reached | Start Ollama, or run `ollama serve`. Then try `--status` again |
| The model is not there | `ollama pull qwen2.5-coder:3b` |
| `PROVIDER_TIMEOUT` or `TASK_TIMEOUT` | The computer is busy, or the text is long. Close other programs or ask about less |
| `TASK_LOG_UNAVAILABLE` | Another NOVA may be using the same data folder. Only one can at a time |
| A log refuses to open | NOVA was stopped while writing. It names the command to run. See [CIE](CIE.md#audit-integrity-and-anchor-migration) |
| The dashboard's address is taken | Another NOVA may be running. If not, don't type your password there |

[API and MCP](API.md) explains the other result codes.

## Update it

```powershell
git pull
python -m unittest discover -s tests
```

To protect real work from a bad update, use [releases](DEPLOYMENT.md#update-testing-and-production-with-releases).

## Remove it

1. If you turned on scheduled backups or monitoring, turn them off first, for each copy you used:

   ```powershell
   python -m nova_intelligence.offsite unschedule --env production
   python -m nova_intelligence.monitor unschedule --env production
   ```

2. **Decide what to keep.** Your notes, records and earlier versions of changed files are in the data folders and in `.nova` in your user folder. [`--backup`](USING.md#back-up-novas-data) copies a data folder.
3. Delete the project folder and `.nova`. This can't be undone.
4. Remove the models with `ollama rm qwen2.5-coder:3b`, and Ollama in Windows' settings, if nothing else uses them.
