"""No task holds its caller past its time limit, and late answers go nowhere."""
import _thread
import socket
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

from nova_intelligence import NovaRuntime
from nova_intelligence.alia import ALIAHTTPClient
from nova_intelligence.orchestration import (ALIAAgent, AgentRegistry, ContextAuthority,
                                             ExecutionResult, LLMAgent, Orchestrator, Task)
from nova_intelligence.providers import NVIDIAProvider, OllamaProvider, ProviderRouter
from tests.test_task_log import ROOT, SECRET, LogBase, ScriptedAgent, make_task

MESSAGES = {"messages": [{"role": "user", "content": "hi"}]}


class OtherAgent(ScriptedAgent):
    NAME = "other"

    def execute(self, task, context):
        return ExecutionResult(task.task_id, task.agent, True)


class LimitBase(LogBase):
    def setUp(self):
        super().setUp()
        self.release = threading.Event()
        self.addCleanup(self.release.set)
        self.log = self.open()

    def slow(self, task):
        self.release.wait(30)
        return ScriptedAgent.result(task, True, output={"text": SECRET})

    def build(self, action=None, limit=0.2, log="default"):
        registry = AgentRegistry()
        self.agent = ScriptedAgent(action or self.slow)
        registry.register(self.agent, limit)
        registry.register(OtherAgent())
        return Orchestrator(registry, self.authority, self.log if log == "default" else log)

    def go(self, orchestrator, task=None):
        started = time.monotonic()
        result = orchestrator.execute(task or make_task(), self.authority.issue("owner"))
        self.took = time.monotonic() - started
        return result

    def wait_for(self, condition):
        deadline = time.monotonic() + 10
        while not condition():
            self.assertLess(time.monotonic(), deadline, "waited too long")
            time.sleep(0.01)


class TestTimeout(LimitBase):
    def test_caller_gets_a_timeout_and_the_late_answer_is_only_logged(self):
        orchestrator = self.build()
        result = self.go(orchestrator)
        self.assertEqual((result.success, result.error_code, result.output),
                         (False, "TASK_TIMEOUT", None))
        self.assertGreaterEqual(result.duration_ms, 190)
        self.assertLess(self.took, 2)
        self.assertEqual(self.actions(), ["task_started", "task_finished"])

        self.release.set()
        self.wait_for(lambda: len(self.actions()) == 3)
        start, finish, late = [r for _, r in self.records()]
        self.assertEqual(self.actions()[2], "task_late")
        self.assertEqual(start["time_limit_s"], 0.2)
        self.assertEqual((finish["run"], finish["error_code"]), (start["run"], "TASK_TIMEOUT"))
        self.assertEqual((late["run"], late["success"]), (start["run"], True))
        self.assertGreater(late["output_bytes"], 0)
        self.assertNotIn(SECRET, repr(self.records()))
        self.log.close()
        self.assertEqual(self.open().interrupted, ())

    def test_late_record_follows_the_timeout_even_if_the_agent_ends_first(self):
        orchestrator, save = self.build(), self.log.finished

        def slow_save(run, result, late=False):
            if not late:  # the agent ends while its timeout is being recorded
                self.release.set()
                time.sleep(0.3)
            save(run, result, late)

        with mock.patch.object(self.log, "finished", slow_save):
            self.go(orchestrator)
            self.wait_for(lambda: len(self.actions()) == 3)
        self.assertEqual(self.actions(), ["task_started", "task_finished", "task_late"])

    def test_agent_is_busy_until_it_ends_and_others_are_not(self):
        orchestrator = self.build()
        self.go(orchestrator)
        result = self.go(orchestrator)
        self.assertEqual((result.error_code, self.agent.calls), ("AGENT_BUSY", 1))
        action, record = self.records()[-1]
        self.assertEqual((action, record["error_code"]), ("task_refused", "AGENT_BUSY"))
        self.assertTrue(self.go(orchestrator, make_task(agent="other")).success)

        self.release.set()
        self.wait_for(lambda: "task_late" in self.actions())
        self.wait_for(lambda: self.go(orchestrator).success)

    def test_agent_that_crashes_late_is_free_again(self):
        def crash(task):
            self.release.wait(30)
            raise RuntimeError(SECRET)

        orchestrator = self.build(crash)
        self.go(orchestrator)
        self.release.set()
        self.wait_for(lambda: "task_late" in self.actions())
        self.assertEqual(self.records()[-1][1]["error_code"], "AGENT_EXECUTION_FAILED")
        self.wait_for(lambda: self.go(orchestrator).error_code == "AGENT_EXECUTION_FAILED")

    def test_closed_log_does_not_leave_the_agent_busy(self):
        orchestrator = self.build()
        self.go(orchestrator)
        self.log.close()
        self.release.set()
        self.wait_for(lambda: self.go(orchestrator).error_code == "TASK_LOG_UNAVAILABLE")

    def test_limit_applies_without_a_log(self):
        self.assertEqual(self.go(self.build(log=None)).error_code, "TASK_TIMEOUT")

    def test_tasks_within_the_limit_can_still_overlap(self):
        together = threading.Barrier(2, timeout=10)

        def meet(task):
            together.wait()  # passes only if both tasks run at the same time
            return ScriptedAgent.result(task, True)

        orchestrator, results = self.build(meet, limit=20), []
        threads = [threading.Thread(target=lambda: results.append(self.go(orchestrator)))
                   for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual([r.success for r in results], [True, True])

    def test_ctrl_c_stops_the_wait_but_the_agent_stays_busy(self):
        # Without a delay it usually arrives while the agent's thread is starting.
        for delay in (0, 0, 0, 0.4):
            with self.subTest(delay=delay):
                def interrupt(task):
                    time.sleep(delay) if delay else None
                    _thread.interrupt_main()
                    return self.slow(task)

                orchestrator = self.build(interrupt, limit=20)
                started = time.monotonic()
                with self.assertRaises(KeyboardInterrupt):
                    self.go(orchestrator)
                self.assertLess(time.monotonic() - started, 5)
                self.assertEqual(self.go(orchestrator).error_code, "AGENT_BUSY")

    def test_agent_is_not_busy_if_its_thread_could_not_start(self):
        orchestrator = self.build(lambda task: ScriptedAgent.result(task, True), limit=20)
        with mock.patch.object(threading.Thread, "start", side_effect=RuntimeError("no room")):
            self.assertEqual(self.go(orchestrator).error_code, "AGENT_EXECUTION_FAILED")
        self.assertTrue(self.go(orchestrator).success)

    def test_an_agent_that_never_returns_does_not_keep_nova_open(self):
        code = ("import threading\n"
                "from tests.test_task_log import *\n"
                "a = ContextAuthority({'owner': ['test:run']}); r = AgentRegistry()\n"
                "r.register(ScriptedAgent(lambda t: threading.Event().wait()), 0.2)\n"
                "print(Orchestrator(r, a).execute(make_task(), a.issue('owner')).error_code)\n")
        child = subprocess.run([sys.executable, "-c", code], cwd=ROOT, timeout=30,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual((child.returncode, child.stdout.strip()), (0, b"TASK_TIMEOUT"),
                         child.stderr)


class TestChoosingTheLimit(LimitBase):
    def limit_used(self, agent_limit, task_limit):
        task = Task("t", "scripted", {}, {}, task_limit)
        self.go(self.build(lambda t: ScriptedAgent.result(t, True), agent_limit), task)
        return self.records()[-2][1]["time_limit_s"]

    def test_a_task_can_ask_for_less_but_not_more(self):
        self.assertEqual(self.limit_used(10, None), 10)
        self.assertEqual(self.limit_used(10, 3), 3)
        self.assertEqual(self.limit_used(10, 3000), 10)

    def test_invalid_limits_are_rejected(self):
        for bad in (0, -1, 3601, 10**400, float("nan"), float("inf"), True, "5"):
            with self.subTest(str(bad)[:10]):
                with self.assertRaises(ValueError):
                    Task("t", "scripted", {}, {}, bad)
                with self.assertRaises(ValueError):
                    AgentRegistry().register(ScriptedAgent(), bad)

    def test_runtime_limits_replace_the_defaults(self):
        router = ProviderRouter({"ollama": OllamaProvider()})
        self.assertEqual(NovaRuntime(router).registry.time_limit("llm"), LLMAgent.TIME_LIMIT)
        runtime = NovaRuntime(router, time_limits={"llm": 5})
        self.assertEqual(runtime.registry.time_limit("llm"), 5)
        with self.assertRaises(ValueError):
            NovaRuntime(router, time_limits={"alia": 5})  # no ALIA client, so no such agent

    def test_defaults_leave_room_for_the_network_timeouts(self):
        for timeout in (OllamaProvider().timeout, NVIDIAProvider("m").timeout):
            self.assertGreater(LLMAgent.TIME_LIMIT, timeout)
        self.assertGreater(ALIAAgent.TIME_LIMIT, ALIAHTTPClient.DEFAULT_TIMEOUT)


class TestSlowServer(LimitBase):
    """A real local server that never finishes its answer."""

    def serve(self, trickle):
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)

        def answer():
            conn, _ = listener.accept()
            with conn:
                conn.recv(65536)
                if trickle:
                    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n")
                while not self.release.wait(0.05):
                    if trickle:
                        conn.sendall(b" ")

        threading.Thread(target=answer, daemon=True).start()
        return "http://127.0.0.1:{}".format(listener.getsockname()[1])

    def ask(self, agent, url, network_timeout, limit):
        client = None
        if agent == "alia":
            client = ALIAHTTPClient(url, "test-password", timeout=network_timeout)
            client._authenticated, client._csrf_token = True, "token"
        router = ProviderRouter({"ollama": OllamaProvider(
            base_url=url if agent == "llm" else "http://127.0.0.1:1", timeout=network_timeout)})
        authority = ContextAuthority({"owner": ["llm:chat", "alia:chat"]})
        runtime = NovaRuntime(router, client, authority, self.log, {agent: limit})
        started = time.monotonic()
        result = runtime.execute(Task("t", agent, MESSAGES, {}), authority.issue("owner"))
        self.assertLess(time.monotonic() - started, 5)
        return result.error_code

    def test_trickling_server_cannot_outlast_the_limit(self):
        # Data every 0.05 s never trips the 1 s network timeout.
        for agent in ("llm", "alia"):
            with self.subTest(agent):
                self.assertEqual(self.ask(agent, self.serve(True), 1, 2), "TASK_TIMEOUT")

    def test_silent_server_gets_its_own_error(self):
        self.assertEqual(self.ask("llm", self.serve(False), 0.3, 10), "PROVIDER_TIMEOUT")
        self.assertEqual(self.ask("alia", self.serve(False), 0.3, 10), "ALIA_TIMEOUT")


if __name__ == "__main__":
    unittest.main()
