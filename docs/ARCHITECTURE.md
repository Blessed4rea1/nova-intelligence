# Architecture

NOVA is one Python program with no packages to install. This page shows its parts, how a request moves through them, and why it is built this way.

## The whole picture

```mermaid
flowchart TB
    subgraph Ways in
        CLI[Commands<br>__main__.py]
        Web[Dashboard<br>dashboard/]
        Py[Python code<br>NovaRuntime]
    end
    CLI --> Actions[actions.py<br>what each command does]
    Web --> Actions
    Actions --> Runtime[runtime.py]
    Py --> Runtime
    Runtime --> Router[Task router<br>suggests an agent]
    Runtime --> Orch[Orchestrator<br>permissions, time limits]
    Orch --> Guardian[Guardian<br>checks each task before it runs]
    Guardian --> Agents[14 agents that<br>use a model]
    Agents --> Providers[Provider router]
    Providers --> Ollama[(Ollama,<br>this computer)]
    Providers -.->|only if a task names it<br>and may use it| Cloud[(Azure, Groq or NVIDIA)]
    Orch --> Critic[Critic<br>labels each answer]
    Orch --> Runner[Tool runner<br>asks you]
    Runner --> Tools[Files, web page, sandbox,<br>commands, memory, MCP]
    Orch --> Log[(Task log)]
    Runner --> Log
    CIE[CIE] -->|proven settings| Router
    Runtime -.->|--alia| ALIA[ALIA's sandbox copy<br>separate program]
```

Dotted lines are used only when you ask for them.

| Part | Where | Its job |
|---|---|---|
| Commands | `__main__.py`, `actions.py` | Reads what you typed and asks you questions. The dashboard uses the same `actions.py`, so both follow the same rules |
| Orchestrator | `orchestration/orchestrator.py` | Checks who asks and what they may do, sets time limits, runs one step after another |
| Agents | `orchestration/specialists.py` | Turn a request into fixed instructions for the model, and read its answer strictly |
| Guardian | `orchestration/task_guardian.py` | Refuses a task that would send notes or likely keys to a cloud model, or change provider |
| Critic | `orchestration/task_critic.py` | Marks an answer `failed` when code can prove it wrong. It never says "correct" |
| Tools | `orchestration/tools.py` and a file for each kind | The only code that acts, and only after an approval |
| Workflows and jobs | `orchestration/workflows.py`, `jobs.py` | Fixed orders of agents and tools, and lists of steps you accepted |
| Azure's rules | `cloud.py` | Azure's settings, sign-in and limits, what may be sent there, and your approval |
| Providers | `providers/` | Talk to Ollama, and to Azure, Groq or NVIDIA if asked |
| Task router | `routing/` | A small word-counting classifier. It suggests an agent without asking a language model |
| CIE | `cie/` | Tests changes to settings and keeps the proven ones |
| ALIA adapter | `alia/` | Starts and talks to a separate copy of ALIA |
| Upkeep | `backup.py`, `offsite.py`, `monitor.py`, `releases.py`, `spaces.py` | Backups, watching, updates, and keeping copies apart |

## One request

Asking NOVA to change a file, from start to finish:

```mermaid
sequenceDiagram
    actor You
    participant N as NOVA's code
    participant M as Model
    participant L as Task log
    You->>N: "Change the rent to 660" --edit lease.md
    N->>N: Check permissions and the folder
    N->>You: May I read this file? Code 4821
    You->>N: 4821
    N->>L: The read has started
    N->>M: The file, marked as information, and your request
    M-->>N: The whole new file, as text
    N->>N: Compare the two versions
    N->>You: These lines change. Code 7306
    You->>N: 7306
    N->>N: Is the file still as you saw it? Save a copy
    N->>N: Replace it in one step
    N->>L: The change has finished
```

The model saw text and returned text. It never touched the file, chose the folder or saw a code. If any check fails, or you type anything else, the file stays as it was.

## One request to Azure

Only with `--mode azure`, or `--mode hybrid` for an agent you listed:

```mermaid
flowchart LR
    Ask[Your request] --> Rules{Allowed copy,<br>source and agent?}
    Rules -->|yes| Money{Within<br>every limit?}
    Money -->|yes| You{You: exactly this<br>text, at this cost?}
    You -->|code typed| Log[Approval and highest<br>cost written down] --> Azure[(Azure, once)]
    Azure --> Count[Real cost<br>replaces the highest]
    Rules -->|no| Stop[Nothing is sent,<br>here or elsewhere]
    Money -->|no| Stop
    You -->|anything else| Stop
```

The mode lasts for one command. A failure ends it, and no other model is tried. Guardian and the provider each check again, so a mistake in one place isn't enough to send something.

## Who decides what

```mermaid
flowchart LR
    Model[Model:<br>suggests] --> Code{NOVA's code:<br>allowed at all?}
    Code -->|no| Stop[Refused<br>and recorded]
    Code -->|yes| Acts{Does it open, change,<br>send or run something?}
    Acts -->|no| Answer[Shown as a draft]
    Acts -->|yes| You{You:<br>this exact action, once?}
    You -->|code typed| Done[Done and recorded]
    You -->|anything else| Stop
```

A few things don't ask: a file you name with `--file`, looking at NOVA's own notes and lists, and a backup or restore you type yourself. [Security and governance](SECURITY.md) has the full list.

## Improving itself

```mermaid
flowchart LR
    M[Measure] --> A[Find weaknesses] --> P[Propose<br>a setting] --> G{Guardian:<br>allowed?}
    G -->|yes| E[Try it apart<br>from production] --> C{Critic: better on<br>new data, and<br>nothing worse?}
    C -->|yes| D[Use it] --> W{Still good<br>in use?}
    W -->|no| R[Go back]
    W -->|yes| M
    R --> M
    G -->|no| X[Dropped,<br>and recorded]
    C -->|no| X
```

CIE changes settings of the two small routers only. It can't change code, instructions, permissions or models. [How CIE works](CIE.md).

## What is stored, and where

All of it is in SQLite databases and plain files in the data folder: the current folder, `--data`, or the copy's own folder.

| File | Holds | Protected by |
|---|---|---|
| `nova_tasks.db` | That each task and action ran, never its text | Hash chain and `.audit-head` |
| `nova_router.db` | The task router's settings and which agents you chose | The same |
| `nova_cie.db` | The inquiry router's settings and tests | The same |
| `nova_memory.db` | Notes you saved. **Not encrypted** | Your Windows account |
| `nova_usage.db` | How much of a cloud model's limits is used | None needed |
| `cloud.json`, `cloud-key.json` in `.nova` | Azure's settings and limits, and your sign-in token, which ends by itself. What was spent is in `nova_usage.db` there, not in the data folder | The token: encrypted by Windows |
| `.nova-backups` | Earlier versions of files NOVA changed | Fingerprints |
| `nova_programs.json`, `nova_programs_reviewed.json` | MCP programs you listed, and the tools you accepted | Compared before each use |
| `.nova` in your user folder | Dashboard sign-in, log of commands, releases, testing and production | Your Windows account |

A hash chain links each record to the one before, and the `.audit-head` file keeps its end outside the database. So a changed, missing or added record shows. Someone who can rewrite both can hide it, which is why a copy off the computer matters.

## Production

Production is meant to run on your own computer, with nothing open to the internet. **This is the design. Until you set it up, only the development copy is in use.**

```mermaid
flowchart TB
    subgraph PC[Your computer]
        subgraph Copies
            Dev[Development<br>project folder, port 8642]
            Test[Testing<br>made-up data, port 8643]
            Prod[Production<br>real work, port 8644]
        end
        Rel[(Numbered releases<br>.nova/releases)]
        Ollama[Ollama]
        Task[Windows Task Scheduler]
        Dev -->|commit, make| Rel
        Rel -->|backup, trial, then use| Test
        Rel -->|only after testing| Prod
        Prod --> Ollama
        Test --> Ollama
        Task -.->|daily| Enc[Encrypted backup]
        Task -.->|hourly| Mon[Monitoring:<br>Windows notification]
        Prod --> Enc
        Prod --> Mon
    end
    GitHub[GitHub: all tests on each<br>pull request, builds releases] -.->|you download, NOVA checks| Rel
    Enc -.-> Drive[(Another drive<br>or cloud folder)]
    Phone[Your phone] -.->|https, password and code| Tunnel[Connection service<br>you choose] -.-> Prod
```

Dotted parts are optional or start only when you say so. [Deployment](DEPLOYMENT.md) has the steps.

The demo server in Azure is separate, temporary and for made-up data only:

```mermaid
flowchart LR
    You([You]) -->|Azure portal,<br>signed in| Bastion[Azure Bastion] --> VM
    subgraph Azure
        subgraph VM[One Windows server]
            N[NOVA release] --> O[Ollama]
            B[Browser on<br>the server] --> N
        end
    end
```

Nothing on the internet can reach the server directly, and the dashboard still answers only the server itself. It has never been run in Azure.

## Why it is built this way

| Choice | Reason | Price |
|---|---|---|
| The model only suggests | A small model is often wrong, and text it reads can mislead it | You are asked more often |
| Python's standard library only | Nothing from strangers to trust, update or pay for | More code of our own, such as the MCP part |
| Local models by default | Private, free, and works without internet | Slower and weaker than a cloud model |
| Fixed workflows, not agents that call each other | You can know in advance what can happen | It can't invent its own way to do a job |
| SQLite and plain files | No server to run, easy to back up | One NOVA at a time for each data folder |
| Refuse when unsure | A missing record or damaged log stops NOVA rather than being repaired quietly | You sometimes have to run a repair command |
| ALIA stays a separate program | A fault in one can't reach the other's data | ALIA's sandbox copy doesn't know what your ALIA remembers |

## Limits

- One person and one Windows computer. There are no accounts for other people.
- One model answer at a time, and at most 4,000 bytes of text in each request.
- Python code in the same process is trusted. The walls are for text, models and code under test.
