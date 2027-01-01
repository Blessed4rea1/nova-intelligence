# What the tests cover

Which tests prove which part of NOVA. `test_map` checks that every file of NOVA and every test file is listed here, so a new one needs a row.

```powershell
python -m unittest discover -s tests
```

GitHub runs them all, on Windows, for every pull request. None of them uses the internet, a real model, your data or a real account.

## The whole system

These use NOVA as you do. Only the model is a stand-in, since a real one answers differently each time.

| What is proved | Tests |
|---|---|
| **From start to finish.** NOVA runs as a program of its own, someone types into it, and the model answers over a real connection. A note, a job of several steps, a changed file, an undo, model-written tests in the real sandbox, a backup and a restore follow each other on the same data | `test_whole` |
| **Cut short.** NOVA is killed while the model writes or while it asks, or the model stops in the middle of a job. Nothing is half done, the records are intact, and the next command works | `test_whole` |
| **Together.** The terminal, dashboard, monitoring and backups all notice one changed record. What CIE learns is what the next request uses | `test_whole` |
| **Azure.** NOVA runs as a program of its own against a stand-in for Azure: a question is approved and answered, NOVA is killed while Azure works, and three programs at once can't pass a limit | `test_cloud` |
| **Attacks.** The model says whatever an attacker wants, on every command and everything the dashboard can start. Nothing happens that you did not allow | `test_attacks`, `test_attacks_page` |
| **The demo** shows what it says, in a temporary folder that is gone afterwards, and stops if NOVA does something else | `test_demo` |
| **A real browser** uses the dashboard | `test_page`, `test_outside` |

## Each part

| Part | Files | Tests |
|---|---|---|
| Commands | `__init__.py`, `__main__.py`, `actions.py`, `runtime.py`, `command_log.py`, `health.py` | `test_ask`, `test_actions`, `test_status`, `test_runtime`, `test_runtime_hardening`, `test_command_log` |
| Permissions and approval | `orchestration/__init__.py`, `orchestration/agent.py`, `orchestration/authority.py`, `orchestration/contracts.py`, `orchestration/orchestrator.py`, `orchestration/registry.py`, `orchestration/tools.py`, `orchestration/limited_run.py` | `test_orchestration_contracts`, `test_orchestration_core`, `test_orchestration_hardening`, `test_tools`, `test_time_limits`, `test_attacks` |
| The specialist agents and their checks | `orchestration/llm_agent.py`, `orchestration/specialists.py`, `orchestration/tables.py`, `orchestration/task_critic.py`, `orchestration/task_guardian.py`, `orchestration/code_checker.py`, `quality.py` | `test_llm_agent`, `test_specialists`, `test_analyst_planner`, `test_guardian_critic`, `test_quality` |
| Fixed steps and jobs | `orchestration/workflows.py`, `orchestration/jobs.py`, `orchestration/passages.py` | `test_workflows`, `test_jobs` |
| Files and changes | `orchestration/files.py`, `orchestration/changes.py` | `test_files`, `test_changes` |
| Weaknesses in a project | `orchestration/defence.py`, `orchestration/weaknesses.py` | `test_defence` |
| Commands that only look | `orchestration/commands.py`, `orchestration/command_list.py` | `test_commands` |
| Sandbox and model-written tests | `orchestration/sandbox.py`, `orchestration/sandbox_check.py`, `orchestration/sandbox_tests.py`, `orchestration/testing.py` | `test_sandbox`, `test_testing` |
| Web pages | `orchestration/web.py`, `orchestration/web_text.py` | `test_web` |
| Memory | `orchestration/memory.py` | `test_memory` |
| MCP programs | `orchestration/mcp.py`, `orchestration/programs.py` | `test_programs` |
| Models | `cloud.py`, `providers/__init__.py`, `providers/azure.py`, `providers/contracts.py`, `providers/groq.py`, `providers/nvidia.py`, `providers/ollama.py`, `providers/router.py`, `providers/transport.py`, `providers/usage.py` | `test_providers`, `test_provider_router`, `test_groq`, `test_azure_provider`, `test_cloud` |
| Choosing an agent | `routing/__init__.py`, `routing/__main__.py`, `routing/examples.py`, `routing/router.py` | `test_routing` |
| CIE | `cie/__init__.py`, `cie/__main__.py`, `cie/agent.py`, `cie/audit_log.py`, `cie/benchmark.py`, `cie/durable.py`, `cie/engine.py`, `cie/guardian.py`, `cie/improve.py`, `cie/integrity.py`, `cie/migrate.py`, `cie/recover.py`, `cie/registry.py`, `cie/store.py`, `cie/telemetry.py` | `test_cie`, `test_cie_durable`, `test_cie_faults`, `test_cie_integrity`, `test_cie_outranked`, `test_cie_registry`, `test_cie_retry`, `test_audit_log` |
| ALIA | `alia/__init__.py`, `alia/adapter_spec.py`, `alia/client.py`, `alia/contracts.py`, `alia/launcher.py`, `alia/live_test.py`, `alia/process.py`, `alia/sandbox.py`, `alia/session.py`, `orchestration/alia_agent.py` | `test_alia_adapter_spec`, `test_alia_agent`, `test_alia_client`, `test_alia_contracts`, `test_alia_launcher`, `test_alia_live_test`, `test_alia_process`, `test_alia_proxy`, `test_alia_sandbox`, `test_alia_session` |
| Records | `records.py`, `history.py`, `orchestration/task_log.py` | `test_records`, `test_history`, `test_task_log` |
| Dashboard | `dashboard/__init__.py`, `dashboard/server.py`, `dashboard/signin.py`, `dashboard/work.py`, `dashboard/outside.py` | `test_dashboard`, `test_work`, `test_page`, `test_outside`, `test_attacks_page` |
| Copies and spaces | `spaces.py` | `test_copies`, `test_spaces` |
| Releases | `releases.py` | `test_releases` |
| Backups | `backup.py`, `offsite.py`, `crypt.py` | `test_backup`, `test_offsite` |
| Monitoring | `monitor.py`, `timetable.py` | `test_monitor`, `test_offsite` |
| Keys | `key_check.py` | `test_key_check` |
| Azure demo | none: its scripts are in `deploy/azure` | `test_azure` |
| This list and the other documents | none | `test_map`, `test_documents` |

## What they don't show

- **Whether a model's answers are good.** `python -m nova_intelligence.quality` measures that with a real model. The results are in [BENCHMARKS.md](BENCHMARKS.md).
- **The real ALIA, Groq, NVIDIA, Azure or a phone.** Stand-ins take their place. `python -m nova_intelligence.alia.live_test` checks the real ALIA, and you start it yourself.
- **Other computers.** Windows 10 and GitHub's Windows are the only ones they have run on.
- **That NOVA is safe.** They catch what someone thought of. The [threat model](THREAT_MODEL.md) says what nothing here stops.
