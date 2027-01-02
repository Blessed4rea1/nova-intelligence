# API and MCP

How programs work with NOVA, and NOVA with them.

| Way | For | Status |
|---|---|---|
| [Python](#from-python) | Your own code, in the same process | The most complete way in |
| [Commands](USING.md) | Scripts and people | Exit codes are 0, 1 and 2. Approvals need a person at the keyboard |
| [The dashboard's requests](#the-dashboards-requests) | The dashboard's own page only | Can change at any time. Other programs are refused |
| [MCP programs](#mcp-programs) | Tools made by others, which NOVA starts | NOVA is an MCP client. **It is not an MCP server**, so other AI programs can't use it as a tool |
| [ALIA](ALIA_ADAPTER.md) | ALIA's own web interface, on this computer | Through a sandbox copy |

There is no public web API, on purpose: it would be a way in for everyone.

## From Python

```python
from nova_intelligence import NovaRuntime
from nova_intelligence.orchestration import ContextAuthority, Task, TaskLog
from nova_intelligence.providers import OllamaProvider, ProviderRouter

authority = ContextAuthority({"sam": ["agent:writer"]})       # who may do what
router = ProviderRouter({"ollama": OllamaProvider("qwen2.5-coder:3b", temperature=0)})
with TaskLog("nova_tasks.db") as log:
    runtime = NovaRuntime(router, authority=authority, task_log=log)
    task = Task("t1", "writer", {"request": "Correct the spelling.", "material": "Helo"}, {})
    result = runtime.execute(task, authority.issue("sam"))
    if result.success:
        print(result.critic["status"], result.output["response"])
    else:
        print(result.error_code)
```

| Name | What it is |
|---|---|
| `ContextAuthority(policy)` | Maps each person or program to its permissions. `issue(name)` makes the sealed context that every task needs. `from_policy_file(path)` reads the policy from JSON |
| `ProviderRouter({name: provider}, default)` | The models NOVA may use. The default is the one named `ollama` if you leave it out |
| `TaskLog(path)` | The record of tasks. Keep it open while NOVA runs |
| `NovaRuntime(router, authority, task_log, ...)` | Puts it together. Also takes `alia_client`, `time_limits`, `task_router`, `tools` and `ask` |
| `Task(id, agent, input, metadata, time_limit)` | One thing to do. `agent` can also be a workflow |
| `runtime.execute(task, context)` | Runs it and returns a result. It doesn't raise for a failed task |
| `result` | `success`, `output`, `error_code`, `error_message`, `duration_ms` and `critic` |
| `runtime.route(request)` | Suggests an agent and runs nothing |

Python code in the same process is trusted. The permissions protect against tasks, text and models, not against your own code.

## The dashboard's requests

The page talks to NOVA with these. They are listed so that you can check them, not as an interface to build on.

| Request | Sends | Answers with |
|---|---|---|
| `POST /api/sign-in` | `password`, and `code` with `--outside` | A `token`, and a cookie |
| `POST /api/sign-out` | `{}` | `{}` |
| `GET /api/health` | | The model, the logs, CIE, and room on the disk |
| `POST /api/activity` | `show`, `skip` | Records, newest first |
| `GET /api/records` | | Whether every record passes its check, and the last backup |
| `GET /api/cie` | | CIE's versions and results |
| `POST /api/ask` | `kind`, `request`, `about` | The `id` of the work that was started |
| `POST /api/work` | `id`, `after` | New lines, the open question if there is one, and what waits |
| `POST /api/answer` | `question`, `reply` | `{}`, or 409 if NOVA no longer asks that |
| `POST /api/stop` | `id` | `{}` |
| `POST /api/forget` | `{}` | `{}`, after beginning a new conversation |
| `GET /api/models` | | The models on this computer, and the one in use |
| `POST /api/model` | `name` | The model now in use |

- **Every request but the sign-in** needs the cookie and the token in `X-Nova-Token`.
- **Only the page itself is answered.** The `Host` must be NOVA's own address, and `Origin` its own page.
- **A body is JSON**, `application/json`, with exactly those fields. An error is `{"error": "..."}` with a status from 400 up. 429 also says how long to wait.

## Permissions
[docs/THREAT_MODEL.md](THREAT_MODEL.md) lists what could go wrong, what stops it, which tests prove it, and what nothing here stops. `tests/test_attacks.py` runs every command that uses a model, with one that says whatever an attacker wants, and `tests/test_attacks_page.py` does the same for the dashboard. [docs/TESTING.md](TESTING.md) lists which tests cover which part.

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
| `PROVIDER_LIMIT_REACHED` | The request could pass a limit you set, so nothing was sent |
| `PROVIDER_NOT_APPROVED` | Nobody approved this exact request to Azure, so nothing was sent |
| `PROVIDER_KEY_REFUSED` | The provider refused the key |
| `PROVIDER_RATE_LIMITED` | The provider gets too many requests |
| `PROVIDER_BUDGET_REACHED` | The spending limit set at the provider is reached |
| `PROVIDER_CONTENT_REFUSED` | The provider's own filter refused the text or the answer |
| `ANSWER_CUT_OFF` | The answer reached its token limit. Nothing of it is used |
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
    ctx = authority.issue("owner")        # after you have authenticated the caller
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

### Using Azure
Use the command's [`--mode`](USING.md#use-your-own-azure-model). `cloud.py` joins the parts that `AzureProvider` can't work without:

| Part | What it does |
|---|---|
| `SpendLimit` | Counts the most a request can cost before it is sent. Limits money for a day and a month, requests for a day, and tokens for a session |
| `Approvals` | Holds a fingerprint of each exact request a person approved. `chat` refuses anything else with `PROVIDER_NOT_APPROVED` |
| `key` | A function that returns the sign-in token when it is needed. An API key, an ended token or one for another service is refused before anything is sent |

- **Permissions:** `llm:cloud` and `llm:azure`. Guardian also wants `"source": "fixed"` or `"typed"` in the task's metadata, which only NOVA's own code should set.
- **No workflow can use it,** because a workflow's steps carry no source.
- **Nothing is tried again,** except in the benchmark: if Azure gets too many requests, that question is sent once more.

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
| `GUARDIAN_SOURCE_NOT_ALLOWED` | NOVA's own code didn't mark the text as one that may go to Azure |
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
