# How NOVA and ALIA connect

ALIA is a separate application with its own code, Python, database and password. NOVA never imports ALIA's code. It starts ALIA as a separate program and talks to it over HTTP on this computer, as a browser would.

| Application | Purpose |
|---|---|
| ALIA | Personal assistant |
| NOVA Intelligence | Decides which agent does a task, checks permissions and results |
| NOVA LINKS MEDIA LTD | Commercial work. Nothing here connects to it |

## The parts

| File in `nova_intelligence/alia` | What it does |
|---|---|
| `sandbox.py`, `adapter_spec.py` | Choose the sandbox's folders and settings, and refuse to start ALIA if a rule is broken |
| `launcher.py` | Runs inside ALIA's program and stops it if a locked setting changes |
| `process.py` | Starts ALIA, waits until it answers, and stops it with everything it started |
| `client.py` | Logs in, sends chat messages, logs out |
| `session.py` | Holds one conversation and recovers from failures |
| `live_test.py` | 12 checks against the real ALIA, run by its owner |

`orchestration/alia_agent.py` makes ALIA one of NOVA's agents. `python -m nova_intelligence --alia FOLDER` uses all of these.

`adapter_spec.py` also describes an interface for running experiments on ALIA (`ALIAAdapter`). It is a design only, and nothing implements it yet.

## What NOVA sends

| Request | When | ALIA's protection |
|---|---|---|
| `GET /login` | Is ALIA up; get the form's CSRF token | None needed |
| `POST /login` | Password and CSRF token | Limited attempts |
| `GET /` | After login, to get the session's CSRF token | Session cookie |
| `POST /api/chat` | `{"messages": [{"role": "user", "content": "..."}]}`; the answer is `{"reply": "..."}` | Session cookie and `X-CSRF-Token` |
| `POST /logout` | At the end | Session cookie and `X-CSRF-Token` |

## Limits

- Only addresses on this computer, never through a proxy. A redirect to another address is refused.
- 2 MiB per request and per answer, 20 messages, 4,000 characters per message. A conversation keeps the newest 18 messages.
- 200 seconds for an answer, and 220 for the whole task.

## Who may use it

NOVA has no way around ALIA's login: without the right password, ALIA refuses the chat request. NOVA then adds its own rules. The caller needs `alia:chat`, and `alia:memory` for messages ALIA treats as memory commands. The command gives only `alia:chat`. The list of memory commands is copied from ALIA, so **if they change in ALIA, change `alia_agent.py` too**.

The password stays in NOVA's memory during the conversation, so that NOVA can log in again. The task log records that a task ran, never its text or the password.

## When something fails

| What happens | Result | What `--alia` does |
|---|---|---|
| Wrong password | `ALIAAuthenticationError` | Asks again, three times at most |
| Login expired during a conversation | `ALIA_AUTHENTICATION_FAILED` | Logs in and sends the question again, once. ALIA had refused it, so it runs only once |
| ALIA stops | `ALIA_REQUEST_FAILED` | Starts ALIA and logs in. Does not repeat the question |
| ALIA doesn't answer in time | `ALIA_TIMEOUT` or `TASK_TIMEOUT` | The same |
| ALIA reports an error but still runs | `ALIA_REQUEST_FAILED` | Shows it. ALIA keeps running |
| ALIA's answer is not in the agreed form | `ALIA_PROTOCOL_ERROR` | Shows it. ALIA keeps running |
| ALIA can't be started again | `ALIAProcessError` | Ends with exit code 2 |
| Another program uses port 5051 | `ALIAProcessError` | Ends with exit code 2, and leaves that program alone |
| ALIA's model would run elsewhere, or Ollama is off | | Sends nothing |
| NOVA is closed or killed | | Windows ends ALIA |

After a restart NOVA sends the earlier messages with the next question, so the conversation continues.

## How it is tested

`tests/test_alia_session.py` runs the command against `tests/fake_alia.py`, a small stand-in that crashes, hangs or ends the login when told to. It shows how NOVA behaves, not how ALIA does. For that, the owner runs `live_test.py`, which needs the password. Run it again after changing ALIA, or anything in `nova_intelligence/alia`.

The sandbox limits mistakes. It does not contain hostile code: see the [threat model](THREAT_MODEL.md#what-nothing-here-stops).
