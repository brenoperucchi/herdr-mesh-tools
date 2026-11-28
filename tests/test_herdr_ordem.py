"""herdr-ordem F-ordem-1: registro append-only, prova de origem, entrega por codigo do can-send, verify."""
import itertools
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path

BIN_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin")
if BIN_DIR not in sys.path:
    sys.path.insert(0, BIN_DIR)

import _herdr_ordem as o  # noqa: E402

CACHE = os.path.expanduser("~/.cache")


def api_with(panes):
    """panes: {pane_id: (has_agent, shell_pid)}; shell_pid None => process_info vazio."""
    def api(*args):
        if args[:2] == ("pane", "list"):
            return {"panes": [{"pane_id": k, "agent": ("claude" if v[0] else None)} for k, v in panes.items()]}
        if args[:2] == ("pane", "process-info"):
            sp = panes[args[3]][1]
            return {"process_info": ({"shell_pid": sp} if sp is not None else {})}
        raise AssertionError(args)
    return api


def chain(*comms, tty=1):
    return [{"pid": 100 + i, "comm": c, "tty_nr": tty} for i, c in enumerate(comms)]


def exe_same(pid):
    return None


def exe_of(chain_comms):
    return lambda pid: chain_comms.get(pid)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=CACHE)
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name) / "state"


class RegistryTest(Base):
    def test_chain_links_and_verifies(self):
        o.append_event(self.base, "issued", id="a")
        o.append_event(self.base, "delivered", id="a")
        entries = o.read_entries(self.base)
        self.assertEqual([e["seq"] for e in entries], [1, 2])
        self.assertEqual(entries[1]["prev"], entries[0]["hash"])
        o.verify_chain(entries)

    def test_edit_in_the_middle_breaks_chain(self):
        for i in range(3):
            o.append_event(self.base, "issued", id=str(i))
        path = self.base / "registry.jsonl"
        lines = path.read_text().splitlines()
        lines[1] = lines[1].replace('"id":"1"', '"id":"X"')
        path.write_text("\n".join(lines) + "\n")
        with self.assertRaises(o.OrdemError):
            o.verify_chain(o.read_entries(self.base))
        with self.assertRaises(o.OrdemError):
            o.append_event(self.base, "delivered", id="2")

    def test_restricted_permissions(self):
        o.append_event(self.base, "issued", id="a")
        self.assertEqual(stat.S_IMODE((self.base / "registry.jsonl").stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.base.stat().st_mode) & 0o077, 0)


class OriginTest(unittest.TestCase):
    def test_agent_pane_in_ancestry_refuses(self):
        api = api_with({"w1:p1": (True, 101), "w1:p2": (False, 999)})
        with self.assertRaisesRegex(o.OrdemError, "pane do agent"):
            o.prove_origin(api, chain=chain("python3", "bash", "claude", "herdr"))

    def test_setsid_without_known_terminal_refuses(self):
        api = api_with({"w1:p1": (True, 5000)})
        with self.assertRaisesRegex(o.OrdemError, "ancestralidade"):
            o.prove_origin(api, chain=chain("python3", "sh", "systemd"))

    def test_pane_without_agent_accepts(self):
        api = api_with({"w1:p1": (True, 5000), "w1:p9": (False, 101)})
        proof = o.prove_origin(api, chain=chain("python3", "bash"), tty_ok=True)
        self.assertEqual(proof["pane"], "w1:p9")

    def test_graphical_terminal_on_top_accepts(self):
        api = api_with({"w1:p1": (True, 5000)})
        proof = o.prove_origin(api, chain=chain("python3", "bash", "foot", "systemd"), tty_ok=True, exe_name=lambda pid: "foot" if pid == 102 else None)
        self.assertEqual(proof["terminal"], "foot")

    def test_real_hyprland_chain_accepts(self):
        api = api_with({"w1:p1": (True, 5000)})
        real = chain("bash", "foot", "Hyprland", "start-hyprland", "systemd")
        proof = o.prove_origin(api, chain=real, tty_ok=True, exe_name=lambda pid: "foot" if pid == 101 else None)
        self.assertEqual(proof["terminal"], "foot")

    def test_tmux_is_refused_as_a_known_limit(self):
        api = api_with({"w1:p1": (True, 5000)})
        with self.assertRaisesRegex(o.OrdemError, "ancestralidade"):
            o.prove_origin(api, chain=chain("bash", "tmux: server", "systemd"), tty_ok=True, exe_name=exe_same)

    def test_unreadable_exe_refuses_terminal(self):
        api = api_with({"w1:p1": (True, 5000)})
        with self.assertRaisesRegex(o.OrdemError, "ancestralidade"):
            o.prove_origin(api, chain=chain("python3", "bash", "foot", "systemd"), tty_ok=True, exe_name=exe_same)

    def test_terminal_not_on_top_refuses(self):
        api = api_with({"w1:p1": (True, 5000)})
        with self.assertRaisesRegex(o.OrdemError, "ancestralidade"):
            o.prove_origin(api, chain=chain("python3", "foot", "python3", "bash"), tty_ok=True, exe_name=lambda pid: "foot")

    def test_terminal_with_other_exe_refuses(self):
        api = api_with({"w1:p1": (True, 5000)})
        with self.assertRaisesRegex(o.OrdemError, "ancestralidade"):
            o.prove_origin(api, chain=chain("python3", "foot"), tty_ok=True, exe_name=lambda pid: "python3")

    def test_no_tty_refuses(self):
        api = api_with({"w1:p9": (False, 101)})
        with self.assertRaisesRegex(o.OrdemError, "TTY"):
            o.prove_origin(api, chain=chain("python3", "bash", tty=0), tty_ok=False)

    def test_read_failure_does_not_presume_human(self):
        def api(*a):
            raise o.OrdemError("herdr fora")
        with self.assertRaises(o.OrdemError):
            o.prove_origin(api, chain=chain("python3", "bash", "foot"), tty_ok=True, exe_name=exe_same)

    def test_incomplete_inventory_refuses(self):
        good = chain("python3", "bash", "foot")
        cases = {
            "sem panes": lambda *a: {},
            "panes nao lista": lambda *a: {"panes": "x"},
            "agent sem process_info": api_with({"w1:p1": (True, None)}),
        }
        for name, api in cases.items():
            with self.subTest(name):
                with self.assertRaises(o.OrdemError):
                    o.prove_origin(api, chain=good, tty_ok=True, exe_name=exe_same)

    def test_agent_pane_without_shell_pid_refuses_but_console_pane_without_it_is_ignored(self):
        o.prove_origin(api_with({"w1:p9": (False, None), "w1:p1": (False, 101)}),
                       chain=chain("python3", "bash"), tty_ok=True)


class ChallengeTest(unittest.TestCase):
    def test_right_code_passes(self):
        out = []
        self.assertTrue(o.challenge(lambda: "123456\n", out.append, generate=lambda: "123456"))
        self.assertIn("123456", out[0])

    def test_wrong_or_empty_refuses(self):
        for answer in ("", "000000", "123456 7"):
            with self.assertRaises(o.OrdemError):
                o.challenge(lambda r=answer: r, lambda s: None, generate=lambda: "123456")


ROUTE = o.current_route()
TARGET = {"name": "llm-bench-exec", "pane_id": "w1:p5", "workspace_id": "w1", "session": "S1", "route": ROUTE}
PROOF = {"pane": None, "terminal": "foot", "chain": ["x"], "uid": 1, "tty": True}


INFO_OK = {"pane_id": "w1:p5", "workspace_id": "w1", "session": "S1"}


def issue(base, target=TARGET, text="Autorizo a janela do llm-bench.\nAgora.", **kw):
    return o.issue(base, target, text, prove=lambda: PROOF, ask=lambda: None, **kw)


class IssueVerifyTest(Base):
    def test_issue_writes_literal_decision_and_verify_checks(self):
        oid, path = issue(self.base)
        self.assertIn("Autorizo a janela do llm-bench.\nAgora.", Path(path).read_text())
        self.assertTrue(Path(path).name.startswith("DECISAO-BRENO-"))
        r = o.verify(self.base, oid, by={"pane": "w1:p3"})
        self.assertEqual(r["text"], "Autorizo a janela do llm-bench.\nAgora.")
        self.assertEqual(r["target"], "llm-bench-exec")
        self.assertEqual(o.read_entries(self.base)[-1]["event"], "verified")

    def test_output_is_honest_about_proof(self):
        oid, _ = issue(self.base)
        r = o.verify(self.base, oid)
        self.assertNotIn("verificada", r)
        self.assertTrue(r["registered"] and r["proof_self_declared"])
        self.assertTrue(r["registry"].endswith("registry.jsonl"))
        self.assertIn("nao e assinatura", r["limit"])

    def test_issue_runs_prove_and_ask_before_writing(self):
        def boom():
            raise o.OrdemError("recusado")
        for kwargs in ({"prove": boom, "ask": lambda: None}, {"prove": lambda: PROOF, "ask": boom}):
            with self.assertRaises(o.OrdemError):
                o.issue(self.base, TARGET, "x", **kwargs)
        self.assertFalse((self.base / "registry.jsonl").exists())
        self.assertEqual(list((self.base / "decisions").glob("*")) if (self.base / "decisions").exists() else [], [])

    def test_unknown_id_is_a_report(self):
        o.append_event(self.base, "issued", id="other")
        with self.assertRaisesRegex(o.OrdemError, "relato"):
            o.verify(self.base, "forged-123")

    def test_tampered_file_fails(self):
        oid, path = issue(self.base, text="texto original")
        Path(path).write_text(Path(path).read_text().replace("texto original", "texto trocado"))
        with self.assertRaisesRegex(o.OrdemError, "adulterada"):
            o.verify(self.base, oid)

    def test_forged_entry_without_file_fails(self):
        o.append_event(self.base, "issued", id="forge", target=TARGET, file=str(self.base / "none.txt"),
                       text_sha256="0" * 64, proof={})
        with self.assertRaises(o.OrdemError):
            o.verify(self.base, "forge")

    def test_target_matches(self):
        oid, _ = issue(self.base)
        self.assertIsNone(o.verify(self.base, oid)["target_matches"])
        self.assertTrue(o.verify(self.base, oid, caller_agent="llm-bench-exec", caller_info=INFO_OK)["target_matches"])
        self.assertFalse(o.verify(self.base, oid, caller_agent="llm-gateway-exec", caller_info=INFO_OK)["target_matches"])

    def test_replacement_generation_with_same_name_does_not_inherit_the_order(self):
        oid, _ = issue(self.base)
        r = o.verify(self.base, oid, caller_agent="llm-bench-exec", caller_info=INFO_OK | {"session": "S2"})
        self.assertFalse(r["target_matches"])
        self.assertFalse(r["target_session_matches"])
        r = o.verify(self.base, oid, caller_agent="llm-bench-exec", caller_info=INFO_OK | {"session": None})
        self.assertFalse(r["target_matches"])

    def test_verify_from_another_route_does_not_match(self):
        oid, _ = issue(self.base)
        old = os.environ.get("HERDR_SESSION")
        os.environ["HERDR_SESSION"] = "outra"
        try:
            r = o.verify(self.base, oid, caller_agent="llm-bench-exec", caller_info=INFO_OK)
        finally:
            if old is None:
                os.environ.pop("HERDR_SESSION")
            else:
                os.environ["HERDR_SESSION"] = old
        self.assertFalse(r["target_matches"])

    def test_same_name_and_session_in_another_pane_or_workspace_does_not_match(self):
        oid, _ = issue(self.base)
        for over in ({"pane_id": "w1:p9"}, {"workspace_id": "w2"}):
            r = o.verify(self.base, oid, caller_agent="llm-bench-exec", caller_info=INFO_OK | over)
            self.assertFalse(r["target_matches"], over)

    def test_same_second_same_target_do_not_collide(self):
        now = datetime(2026, 11, 27, 23, 40, 0)
        a, pa = issue(self.base, now=now)
        b, pb = issue(self.base, now=now)
        self.assertNotEqual(pa, pb)
        o.verify(self.base, a)
        o.verify(self.base, b)

    def test_failed_append_leaves_no_orphan_file(self):
        original = o.append_event
        o.append_event = lambda *a, **k: (_ for _ in ()).throw(OSError("disco"))
        try:
            with self.assertRaises(OSError):
                issue(self.base)
        finally:
            o.append_event = original
        self.assertEqual(list((self.base / "decisions").glob("*")), [])

    def test_failure_after_the_pointer_was_written_keeps_the_decision(self):
        original = o._fsync_dir
        calls = {"n": 0}

        def flaky(path):
            calls["n"] += 1
            if calls["n"] == 2:  # sync do diretorio do registro, depois da linha issued ja gravada
                raise OSError("sync")
            return original(path)
        o._fsync_dir = flaky
        try:
            with self.assertRaises(OSError):
                issue(self.base)
        finally:
            o._fsync_dir = original
        self.assertEqual(len(list((self.base / "decisions").glob("*"))), 1)
        self.assertEqual(o.read_entries(self.base)[0]["event"], "issued")

    def test_invalid_text(self):
        for t in ("", "   ", "a\x1b[31m", "x" * (o.TEXT_LIMIT + 1)):
            with self.assertRaises(o.OrdemError):
                o.validate_text(t)

    def test_marker_and_delivered_text(self):
        t = o.delivered_text("ID1", "/x/DECISAO-BRENO-a.txt", "faca isso")
        first, rest = t.split("\n", 1)
        self.assertTrue(first.startswith("[ORDEM DO BRENO (console) id=ID1"))
        self.assertIn("nao e assinatura", first)
        self.assertNotIn("verificada", first)
        self.assertIn("herdr-ordem verify ID1", first)
        self.assertEqual(rest, "faca isso")


class DeliverTest(Base):
    def setUp(self):
        super().setUp()
        self.oid, _ = issue(self.base)
        self.sent = []

    def info(self, **over):
        d = {"name": "llm-bench-exec", "pane_id": "w1:p5", "workspace_id": "w1", "agent_session": {"value": "S1"}}
        d.update(over)
        return d

    def run_deliver(self, codes, prompt_result=("accepted", None), wait=0, info=None, doc_pane="w1:p5", reserve=None,
                    second_codes=None):
        it = itertools.chain(codes, itertools.repeat(codes[-1]))
        second = iter(second_codes) if second_codes is not None else None
        ticks = iter(range(0, 1000))
        calls = {"n": 0}

        def can_send(name):
            calls["n"] += 1
            if second is not None and calls["n"] % 2 == 0:
                return next(second), {"pane": doc_pane}
            return next(it), {"pane": doc_pane}

        def prompt(pane, text, target):
            self.sent.append((pane, text))
            if isinstance(prompt_result, Exception):
                raise prompt_result
            return prompt_result
        return o.deliver(self.base, self.oid, TARGET, "TEXT", can_send, lambda a: info or self.info(), prompt,
                         wait=wait, sleep=lambda s: None, clock=lambda: next(ticks), reserve=reserve)

    def last_event(self):
        return o.read_entries(self.base)[-1]["event"]

    def test_code_0_delivers_once(self):
        r = self.run_deliver([0, 0])
        self.assertEqual(r["receipt"], "submitted")
        self.assertEqual(self.sent, [("w1:p5", "TEXT")])
        self.assertEqual([e["event"] for e in o.read_entries(self.base)][-2:], ["attempt", "delivered"])

    def test_draft_dialog_blocked_and_read_failure_never_type(self):
        for c in (1, 2, 3, 4):
            r = self.run_deliver([c])
            self.assertEqual(r["receipt"], "held", c)
            self.assertIn("reentregar", r["next"])
        self.assertEqual(self.sent, [])

    def test_shell_refuses(self):
        r = self.run_deliver([5])
        self.assertEqual((r["receipt"], self.sent), ("refused", []))

    def test_wait_until_box_frees(self):
        r = self.run_deliver([1, 1, 0, 0], wait=100)
        self.assertEqual(r["receipt"], "submitted")
        self.assertEqual(len(self.sent), 1)

    def test_guard_is_rechecked_under_the_reservation(self):
        # rascunho aparece entre a primeira leitura e a reserva: nada e digitado
        r = self.run_deliver([0], second_codes=[1])
        self.assertEqual(r["receipt"], "held")
        self.assertEqual(self.sent, [])

    def test_busy_reservation_holds_without_typing(self):
        import contextlib

        @contextlib.contextmanager
        def busy(info):
            raise o.ReservationBusy("reserva ocupada: x")
            yield
        r = self.run_deliver([0], reserve=busy)
        self.assertEqual(r["receipt"], "held")
        self.assertEqual(self.sent, [])

    def test_timeout_is_uncertain_and_blocks_redelivery(self):
        r = self.run_deliver([0, 0], prompt_result=subprocess.TimeoutExpired("herdr", 30))
        self.assertEqual(r["receipt"], "uncertain")
        self.assertEqual(self.last_event(), "uncertain")
        with self.assertRaisesRegex(o.OrdemError, "uncertain"):
            self.run_deliver([0, 0])
        self.assertEqual(len(self.sent), 1)

    def test_unreadable_receipt_is_uncertain(self):
        r = self.run_deliver([0, 0], prompt_result=("unknown", "recibo ilegivel"))
        self.assertEqual(r["receipt"], "uncertain")

    def test_clear_rejection_allows_retry(self):
        r = self.run_deliver([0, 0], prompt_result=("rejected", "agent_blocked"))
        self.assertEqual(r["receipt"], "refused")
        r2 = self.run_deliver([0, 0])
        self.assertEqual(r2["receipt"], "submitted")

    def test_confirmed_not_arrived_reopens(self):
        self.run_deliver([0, 0], prompt_result=("unknown", "x"))
        o.confirm_not_arrived(self.base, self.oid, o.last_attempt_seq(self.base, self.oid))
        self.assertEqual(self.run_deliver([0, 0])["receipt"], "submitted")

    def test_confirm_requires_uncertain_state(self):
        with self.assertRaises(o.OrdemError):
            o.confirm_not_arrived(self.base, self.oid, 1)

    def test_stale_confirmation_does_not_reopen_a_newer_attempt(self):
        self.run_deliver([0], prompt_result=("unknown", "x"))      # tentativa A, incerta
        seen = o.last_attempt_seq(self.base, self.oid)              # o operador observa A
        o.confirm_not_arrived(self.base, self.oid, seen)            # outra execucao confirma A
        self.run_deliver([0], prompt_result=("unknown", "y"))      # e envia B, tambem incerta
        with self.assertRaisesRegex(o.OrdemError, "desatualizada"):
            o.confirm_not_arrived(self.base, self.oid, seen)        # a confirmacao antiga nao vale para B
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(o.pending(self.base)[0]["state"], "uncertain")

    def test_confirm_during_a_live_attempt_is_refused(self):
        entered, release, out = threading.Event(), threading.Event(), {}

        def slow_prompt(pane, text, target):
            self.sent.append(pane)
            entered.set()
            release.wait(10)
            return "accepted", None

        def first():
            out["r"] = o.deliver(self.base, self.oid, TARGET, "TEXT", lambda a: (0, {"pane": "w1:p5"}),
                                 lambda a: self.info(), slow_prompt, wait=0, sleep=lambda s: None)
        t = threading.Thread(target=first)
        t.start()
        self.assertTrue(entered.wait(10))
        try:
            with self.assertRaisesRegex(o.OrdemError, "em andamento"):
                o.confirm_not_arrived(self.base, self.oid, o.last_attempt_seq(self.base, self.oid))
            r = o.deliver(self.base, self.oid, TARGET, "TEXT", lambda a: (0, {"pane": "w1:p5"}),
                          lambda a: self.info(), lambda p, t, g: self.sent.append("segundo") or ("accepted", None),
                          wait=0, sleep=lambda s: None)
            self.assertEqual(r["receipt"], "held")
        finally:
            release.set()
            t.join()
        self.assertEqual(out["r"]["receipt"], "submitted")
        self.assertEqual(self.sent, ["w1:p5"])

    def test_orphan_attempt_is_uncertain_and_confirmable_when_nobody_holds_it(self):
        o.append_event(self.base, "attempt", id=self.oid)
        self.assertEqual(o.pending(self.base)[0]["state"], "uncertain")
        o.confirm_not_arrived(self.base, self.oid, o.last_attempt_seq(self.base, self.oid))
        self.assertEqual(o.pending(self.base)[0]["state"], "pending")

    def test_delivered_cannot_be_redelivered(self):
        self.run_deliver([0, 0])
        with self.assertRaisesRegex(o.OrdemError, "delivered"):
            self.run_deliver([0, 0])
        self.assertEqual(len(self.sent), 1)

    def test_concurrent_deliveries_send_once(self):
        results, barrier = [], threading.Barrier(4)

        def worker():
            barrier.wait()
            try:
                results.append(o.deliver(self.base, self.oid, TARGET, "TEXT", lambda a: (0, {"pane": "w1:p5"}),
                                         lambda a: self.info(),
                                         lambda p, t, g: (self.sent.append(p), ("accepted", None))[1],
                                         wait=0, sleep=lambda s: None))
            except o.OrdemError as exc:
                results.append(exc)
        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(sum(isinstance(r, dict) and r["receipt"] == "submitted" for r in results), 1)

    def test_replaced_agent_gets_nothing(self):
        for over in ({"pane_id": "w1:p9"}, {"agent_session": {"value": "S2"}}, {"agent_session": None},
                     {"workspace_id": "w2"}):
            r = self.run_deliver([0, 0], info=self.info(**over))
            self.assertEqual(r["receipt"], "refused", over)
        self.assertEqual(self.sent, [])

    def test_other_route_gets_nothing(self):
        old = os.environ.get("HERDR_SESSION")
        os.environ["HERDR_SESSION"] = "outra"
        try:
            r = self.run_deliver([0, 0])
        finally:
            if old is None:
                os.environ.pop("HERDR_SESSION")
            else:
                os.environ["HERDR_SESSION"] = old
        self.assertEqual(r["receipt"], "refused")
        self.assertEqual(self.sent, [])

    def test_guard_pane_mismatch_or_missing_gets_nothing(self):
        for pane in ("w1:p9", None):
            r = self.run_deliver([0, 0], doc_pane=pane)
            self.assertEqual(r["receipt"], "refused")
        self.assertEqual(self.sent, [])

    def test_pending_lists_states(self):
        self.run_deliver([1])
        self.assertEqual(o.pending(self.base)[0]["state"], "pending")
        self.run_deliver([0, 0], prompt_result=("unknown", "x"))
        self.assertEqual(o.pending(self.base)[0]["state"], "uncertain")

    def test_last_guard_after_the_attempt_blocks_the_prompt(self):
        # chamadas ao can-send: 1 inicial, 2 sob a reserva, 3 depois de gravar a tentativa
        for third, receipt in ((1, "held"), (5, "refused")):
            self.sent.clear()
            it = iter([0, 0, third])
            r = o.deliver(self.base, self.oid, TARGET, "TEXT", lambda a: (next(it), {"pane": "w1:p5"}),
                          lambda a: self.info(), lambda p, t, g: self.sent.append(p) or ("accepted", None),
                          wait=0, sleep=lambda s: None)
            self.assertEqual(r["receipt"], receipt, third)
            self.assertEqual(self.sent, [])
            self.assertEqual(o.pending(self.base)[0]["state"], "pending")  # tentativa encerrada antes do envio

    def test_timeout_resolving_the_target_before_the_prompt_aborts_without_sending(self):
        calls = {"n": 0}

        def resolve(a):
            calls["n"] += 1
            if calls["n"] == 2:  # a resolucao posterior a ultima guarda
                raise subprocess.TimeoutExpired("herdr", 30)
            return self.info()
        r = o.deliver(self.base, self.oid, TARGET, "TEXT", lambda a: (0, {"pane": "w1:p5"}), resolve,
                      lambda p, t, g: self.sent.append(p) or ("accepted", None), wait=0, sleep=lambda s: None)
        self.assertEqual(r["receipt"], "held")
        self.assertEqual(self.sent, [])
        self.assertEqual(o.pending(self.base)[0]["state"], "pending")

    def test_abort_not_recorded_gives_a_receipt_consistent_with_the_durable_state(self):
        original = o.append_event

        def flaky(base, event, **kw):
            if event == "attempt_aborted":
                raise OSError(28, "ENOSPC")
            return original(base, event, **kw)
        o.append_event = flaky
        try:
            it = iter([0, 0, 1])
            r = o.deliver(self.base, self.oid, TARGET, "TEXT", lambda a: (next(it), {"pane": "w1:p5"}),
                          lambda a: self.info(), lambda p, t, g: self.sent.append(p) or ("accepted", None),
                          wait=60, sleep=lambda s: None)
        finally:
            o.append_event = original
        self.assertEqual((r["receipt"], r["id"]), ("uncertain", self.oid))
        self.assertIn("sem chamada", r["message"])
        self.assertEqual(self.sent, [])
        self.assertEqual(o.pending(self.base)[0]["state"], "uncertain")
        self.assertEqual(o.pending(self.base)[0]["attempt_seq"], r["attempt_seq"])

    def test_truncated_utf8_in_the_registry_is_a_structured_error(self):
        with open(self.base / "registry.jsonl", "ab") as fh:
            fh.write("{\"nome\": \"aç".encode()[:-1])  # termina no meio do caractere
        with self.assertRaisesRegex(o.OrdemError, "corrompido"):
            o.read_entries(self.base)

    def test_utf8_corruption_after_a_sent_prompt_is_uncertain_with_id(self):
        original = o.append_event

        def corrupt(base, event, **kw):
            if event == "delivered":
                with open(self.base / "registry.jsonl", "ab") as fh:
                    fh.write("ação".encode()[:2])
                return original(base, event, **kw)
            return original(base, event, **kw)
        o.append_event = corrupt
        try:
            r = self.run_deliver([0])
        finally:
            o.append_event = original
        self.assertEqual((r["receipt"], r["id"]), ("uncertain", self.oid))
        self.assertEqual(len(self.sent), 1)

    def test_confirmation_is_not_recorded_if_the_binding_changed_during_the_challenge(self):
        self.run_deliver([0], prompt_result=("unknown", "x"))
        seq = o.last_attempt_seq(self.base, self.oid)
        with self.assertRaisesRegex(o.OrdemError, "mudou"):
            o.confirm_not_arrived(self.base, self.oid, seq, still_bound=lambda: False)
        self.assertEqual(o.pending(self.base)[0]["state"], "uncertain")
        self.assertEqual(len(self.sent), 1)
        o.confirm_not_arrived(self.base, self.oid, seq, still_bound=lambda: True)
        self.assertEqual(o.pending(self.base)[0]["state"], "pending")

    def test_explicit_default_session_ignores_the_inherited_socket(self):
        saved = {k: os.environ.get(k) for k in ("HERDR_SOCKET_PATH", "XDG_CONFIG_HOME", "HERDR_SESSION")}
        try:
            os.environ["HERDR_SESSION"] = "default"
            os.environ["HERDR_SOCKET_PATH"] = "/home/brenoperucchi/.cache/socket-herdado.sock"
            os.environ["XDG_CONFIG_HOME"] = "/home/brenoperucchi/.cache/cfg-a"
            a = o.current_route()
            os.environ["XDG_CONFIG_HOME"] = "/home/brenoperucchi/.cache/cfg-b"
            b = o.current_route()
            self.assertFalse(o.same_route(a, b))
            self.assertTrue(a["socket"].endswith("cfg-a/herdr/herdr.sock"))
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_unrepresentable_environments_refuse_instead_of_falling_back(self):
        keys = ("HERDR_SOCKET_PATH", "XDG_CONFIG_HOME", "HERDR_SESSION", "HOME")
        saved = {k: os.environ.get(k) for k in keys}

        def env(**kw):
            for k in keys:
                os.environ.pop(k, None)
            os.environ["HOME"] = "/home/brenoperucchi"
            for k, v in kw.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        try:
            for bad in (dict(HERDR_SOCKET_PATH=""), dict(HERDR_SOCKET_PATH="relativo.sock"),
                        dict(XDG_CONFIG_HOME=""), dict(XDG_CONFIG_HOME="rel"), dict(HOME=None),
                        dict(HERDR_SESSION="a/b"), dict(HERDR_SESSION="..")):
                env(**bad)
                with self.assertRaisesRegex(o.OrdemError, "indeterminada", msg=str(bad)):
                    o.current_route()
            # sessao explicita valida ignora o override do socket, inclusive vazio
            env(HERDR_SESSION="lab", HERDR_SOCKET_PATH="")
            self.assertTrue(o.current_route()["socket"].endswith("/.config/herdr/sessions/lab/herdr.sock"))
            env(HERDR_SESSION="default", HERDR_SOCKET_PATH="")
            self.assertTrue(o.current_route()["socket"].endswith("/.config/herdr/herdr.sock"))
            # XDG_CONFIG_HOME absoluto vale, como no Herdr
            env(XDG_CONFIG_HOME="/home/brenoperucchi/.cache/cfg-z")
            self.assertEqual(o.current_route()["socket"], "/home/brenoperucchi/.cache/cfg-z/herdr/herdr.sock")
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_confirm_revalidation_does_not_hold_the_registry_lock(self):
        self.run_deliver([0], prompt_result=("unknown", "x"))
        seq = o.last_attempt_seq(self.base, self.oid)
        other, _ = issue(self.base, text="outra ordem")
        entered, release, done = threading.Event(), threading.Event(), threading.Event()

        def slow_bound():
            entered.set()
            release.wait(10)
            return True
        t = threading.Thread(target=lambda: o.confirm_not_arrived(self.base, self.oid, seq, still_bound=slow_bound))
        t.start()
        self.assertTrue(entered.wait(10))
        try:
            def append():
                o.append_event(self.base, "verified", id=other)
                done.set()
            a = threading.Thread(target=append)
            a.start()
            self.assertTrue(done.wait(5), "append_event ficou preso na trava do registro durante a revalidacao")
            a.join()
        finally:
            release.set()
            t.join()

    def test_default_session_alias_and_same_socket_are_the_same_route(self):
        saved = {k: os.environ.get(k) for k in ("HERDR_SOCKET_PATH", "XDG_CONFIG_HOME", "HERDR_SESSION")}
        try:
            os.environ.pop("HERDR_SOCKET_PATH", None)
            os.environ["XDG_CONFIG_HOME"] = "/home/brenoperucchi/.cache/cfg-x"
            os.environ.pop("HERDR_SESSION", None)
            plain = o.current_route()
            os.environ["HERDR_SESSION"] = "default"
            self.assertTrue(o.same_route(plain))
            os.environ["HERDR_SESSION"] = "lab"
            lab = o.current_route()
            self.assertFalse(o.same_route(plain))
            # mesmo socket pelo nome ou por acesso explicito: identidade e o socket, nao o rotulo da sessao
            os.environ.pop("HERDR_SESSION")
            os.environ["HERDR_SOCKET_PATH"] = lab["socket"]
            self.assertTrue(o.same_route(lab))
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_transient_final_guard_waits_and_then_sends_once(self):
        # 1 inicial, 2 sob a reserva, 3 final=1 (transitorio); depois livre
        it = iter([0, 0, 1, 0, 0, 0])
        ticks = iter(range(0, 1000))
        r = o.deliver(self.base, self.oid, TARGET, "TEXT", lambda a: (next(it), {"pane": "w1:p5"}),
                      lambda a: self.info(), lambda p, t, g: self.sent.append(p) or ("accepted", None),
                      wait=60, sleep=lambda s: None, clock=lambda: next(ticks))
        self.assertEqual(r["receipt"], "submitted")
        self.assertEqual(self.sent, ["w1:p5"])
        self.assertIn("attempt_aborted", [e["event"] for e in o.read_entries(self.base)])

    def test_guard_timeout_before_the_prompt_is_retomable_and_sends_nothing(self):
        calls = {"n": 0}

        def can_send(a):
            calls["n"] += 1
            if calls["n"] == 3:
                raise subprocess.TimeoutExpired("can-send", 30)
            return 0, {"pane": "w1:p5"}
        r = o.deliver(self.base, self.oid, TARGET, "TEXT", can_send, lambda a: self.info(),
                      lambda p, t, g: self.sent.append(p) or ("accepted", None), wait=0, sleep=lambda s: None)
        self.assertEqual(r["receipt"], "held")
        self.assertEqual(self.sent, [])
        self.assertEqual(o.pending(self.base)[0]["state"], "pending")

    def test_generation_swapped_during_the_final_guard_gets_nothing(self):
        infos = iter([self.info(), self.info(agent_session={"value": "S2"})])
        r = o.deliver(self.base, self.oid, TARGET, "TEXT", lambda a: (0, {"pane": "w1:p5"}),
                      lambda a: next(infos), lambda p, t, g: self.sent.append(p) or ("accepted", None),
                      wait=0, sleep=lambda s: None)
        self.assertEqual(r["receipt"], "refused")
        self.assertEqual(self.sent, [])
        self.assertEqual(o.pending(self.base)[0]["state"], "pending")

    def test_reservation_is_taken_for_the_registered_target(self):
        import contextlib
        seen = []

        @contextlib.contextmanager
        def reserve(info):
            seen.append(info)
            yield
        self.run_deliver([0], reserve=reserve)
        self.assertEqual(seen, [TARGET])

    def test_integrity_error_after_a_sent_prompt_is_uncertain_with_id_and_seq(self):
        original = o.append_event

        def broken(base, event, **kw):
            if event == "delivered":
                raise o.OrdemError("registro corrompido na linha 9")
            return original(base, event, **kw)
        o.append_event = broken
        try:
            r = self.run_deliver([0])
        finally:
            o.append_event = original
        self.assertEqual((r["receipt"], r["id"]), ("uncertain", self.oid))
        self.assertEqual(len(self.sent), 1)
        self.assertIn(f"--confirmo-nao-chegou {r['attempt_seq']}", r["next"])
        self.assertEqual(o.pending(self.base)[0]["attempt_seq"], r["attempt_seq"])

    def test_uncertain_receipt_shows_the_attempt_seq(self):
        r = self.run_deliver([0], prompt_result=("unknown", "x"))
        self.assertEqual(r["receipt"], "uncertain")
        self.assertEqual(r["attempt_seq"], o.last_attempt_seq(self.base, self.oid))
        self.assertIn(f"--confirmo-nao-chegou {r['attempt_seq']}", r["next"])

    def test_failure_recording_the_outcome_after_a_sent_prompt_is_uncertain_with_id(self):
        original = o.append_event

        def flaky(base, event, **kw):
            if event == "delivered":
                raise OSError(28, "ENOSPC")
            return original(base, event, **kw)
        o.append_event = flaky
        try:
            r = self.run_deliver([0])
        finally:
            o.append_event = original
        self.assertEqual((r["receipt"], r["id"]), ("uncertain", self.oid))
        self.assertEqual(len(self.sent), 1)
        with self.assertRaisesRegex(o.OrdemError, "uncertain"):
            self.run_deliver([0])
        self.assertEqual(len(self.sent), 1)

    def test_named_session_route_uses_the_sessions_directory(self):
        saved = {k: os.environ.get(k) for k in ("HERDR_SOCKET_PATH", "XDG_CONFIG_HOME", "HERDR_SESSION")}
        try:
            os.environ["HERDR_SESSION"] = "lab"
            os.environ["HERDR_SOCKET_PATH"] = "/home/brenoperucchi/.cache/socket-herdado.sock"
            os.environ["XDG_CONFIG_HOME"] = "/home/brenoperucchi/.cache/cfg-a"
            a = o.current_route()
            os.environ["XDG_CONFIG_HOME"] = "/home/brenoperucchi/.cache/cfg-b"
            b = o.current_route()
            self.assertNotEqual(a, b)
            self.assertTrue(a["socket"].endswith("cfg-a/herdr/sessions/lab/herdr.sock"))
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_route_is_normalized_and_other_server_is_route_changed(self):
        saved = {k: os.environ.get(k) for k in ("HERDR_SOCKET_PATH", "XDG_CONFIG_HOME", "HERDR_SESSION")}
        agent = {"name": "llm-bench-exec", "pane_id": "w1:p5", "workspace_id": "w1", "agent_session": {"value": "S1"}}
        try:
            os.environ.pop("HERDR_SESSION", None)
            os.environ.pop("XDG_CONFIG_HOME", None)
            os.environ["HERDR_SOCKET_PATH"] = os.path.join(os.path.expanduser("~"), ".config", "herdr", "herdr.sock")
            target = {**TARGET, "route": o.current_route()}
            os.environ.pop("HERDR_SOCKET_PATH")  # console fora do Herdr: mesmo servidor, pelo caminho padrao
            self.assertTrue(o.same_target(target, agent))
            os.environ["XDG_CONFIG_HOME"] = "/home/brenoperucchi/.cache/outro-config"
            self.assertFalse(o.same_target(target, agent))
            self.assertTrue(o.route_differs(target))
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_short_write_never_reaches_the_prompt(self):
        original = os.write
        calls = {"n": 0}

        def short(fd, data):
            calls["n"] += 1
            if calls["n"] == 1:
                return original(fd, bytes(data)[:6])
            raise OSError(28, "ENOSPC")
        o.os.write = short
        try:
            with self.assertRaises(OSError):
                self.run_deliver([0, 0])
        finally:
            o.os.write = original
        self.assertEqual(self.sent, [])


class TargetIdentityTest(unittest.TestCase):
    def test_target_requires_name_pane_and_session(self):
        base = {"name": "a", "pane_id": "p", "workspace_id": "w", "agent_session": {"value": "S"}}
        self.assertEqual(o.target_record(base)["session"], "S")
        for broken in ({"agent_session": None}, {"agent_session": {}}, {"name": None}, {"pane_id": ""}):
            with self.assertRaises(o.OrdemError):
                o.target_record({**base, **broken})

    def test_two_records_without_session_are_not_equal(self):
        self.assertFalse(o.same_target({"name": "a", "pane_id": "p", "workspace_id": "w", "session": None,
                                        "route": ROUTE},
                                       {"name": "a", "pane_id": "p", "workspace_id": "w", "agent_session": None}))


FAKE_HERDR = r"""#!/bin/sh
case "$*" in
  *"agent get nao-existe-exec"*) echo '{"error":{"code":"agent_not_found","message":"nope"}}' >&2; exit 1;;
  *"agent get"*) echo '{"result":{"agent":{"name":"alvo-exec","pane_id":"w1:p5","workspace_id":"w1","agent_session":{"value":"S1"}},"type":"agent_info"}}';;
  *"pane list"*) echo '{"result":{"panes":[{"pane_id":"w1:p9","agent":null}]}}';;
  *"process-info"*) echo "{\"result\":{\"process_info\":{\"shell_pid\":$FAKE_SHELL_PID}}}";;
  *) echo '{"error":{"code":"x"}}' >&2; exit 1;;
esac
"""


class CliTest(Base):
    def run_cli(self, *args):
        fake = Path(self.tmp.name) / "fakebin"
        fake.mkdir(exist_ok=True)
        (fake / "herdr").write_text(FAKE_HERDR)
        (fake / "herdr").chmod(0o755)
        env = dict(os.environ, HERDR_ORDEM_STATE=str(self.base), FAKE_SHELL_PID=str(os.getpid()))
        env.pop("HERDR_SESSION", None)
        runner = ("import sys; sys.path.insert(0, %r); import _herdr_dispatch as c; c.HERDR = %r; "
                  "from importlib.machinery import SourceFileLoader as L; "
                  "m = L('herdr_ordem_cli', %r).load_module(); sys.exit(m.main(sys.argv[1:]))"
                  % (BIN_DIR, str(fake / "herdr"), os.path.join(BIN_DIR, "herdr-ordem")))
        return subprocess.run([sys.executable, "-c", runner, *args], capture_output=True,
                              text=True, stdin=subprocess.DEVNULL, env=env, timeout=60)

    def test_refuses_without_tty_and_writes_nothing(self):
        r = self.run_cli("alvo-exec", "texto")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("TTY", r.stdout)
        self.assertEqual(json.loads(r.stdout)["receipt"], "refused")
        self.assertFalse((self.base / "registry.jsonl").exists())

    def test_unknown_target_refuses_before_anything(self):
        r = self.run_cli("nao-existe-exec", "texto")
        self.assertEqual(r.returncode, 2)
        self.assertIn("agent_not_found", r.stdout)
        self.assertNotIn("TTY", r.stdout)
        self.assertFalse((self.base / "registry.jsonl").exists())

    def test_verify_unknown_id_is_a_report(self):
        r = self.run_cli("verify", "forjado")
        self.assertEqual(r.returncode, 2)
        self.assertIn("relato", r.stdout)


class PromptAdapterTest(unittest.TestCase):
    """O adaptador de `herdr agent prompt` da CLI: so recibo valido do mesmo vinculo e 'accepted'."""

    @classmethod
    def setUpClass(cls):
        from importlib.machinery import SourceFileLoader
        import importlib.util
        loader = SourceFileLoader("herdr_ordem_cli_t", os.path.join(BIN_DIR, "herdr-ordem"))
        spec = importlib.util.spec_from_loader("herdr_ordem_cli_t", loader)
        cls.cli = importlib.util.module_from_spec(spec)
        loader.exec_module(cls.cli)

    def run_prompt(self, returncode, stdout="", stderr="", raises=None):
        cli = self.cli
        original = cli.subprocess.run

        def fake(*a, **k):
            if raises:
                raise raises
            return subprocess.CompletedProcess(a, returncode, stdout, stderr)
        cli.subprocess.run = fake
        try:
            return cli.prompt("w1:p5", "t", TARGET)
        finally:
            cli.subprocess.run = original

    def receipt(self, **over):
        agent = {"name": "llm-bench-exec", "pane_id": "w1:p5", "workspace_id": "w1", "agent_session": {"value": "S1"}}
        agent.update(over)
        return json.dumps({"result": {"type": "agent_prompted", "agent": agent}})

    def test_valid_receipt_is_accepted(self):
        self.assertEqual(self.run_prompt(0, self.receipt())[0], "accepted")

    def test_receipt_of_another_generation_is_unknown(self):
        for over in ({"agent_session": {"value": "S2"}}, {"pane_id": "w1:p9"}, {"agent_session": None}):
            self.assertEqual(self.run_prompt(0, self.receipt(**over))[0], "unknown", over)

    def test_exit_zero_without_receipt_is_unknown(self):
        self.assertEqual(self.run_prompt(0, "{}")[0], "unknown")
        self.assertEqual(self.run_prompt(0, "lixo")[0], "unknown")

    def test_only_safe_refusal_codes_reopen(self):
        for code in ("agent_blocked", "agent_not_found", "pane_not_found"):
            self.assertEqual(self.run_prompt(1, stderr=json.dumps({"error": {"code": code}}))[0], "rejected", code)
        for code in ("timeout", "agent_prompt_failed", "io_error", "desconhecido"):
            self.assertEqual(self.run_prompt(1, stderr=json.dumps({"error": {"code": code}}))[0], "unknown", code)

    def test_reservation_only_wraps_lock_entry_not_the_body(self):
        info = {"name": "x-exec", "pane_id": "w1:p5", "workspace_id": "w1"}
        with self.assertRaises(OSError):
            with self.cli.reservation(info):
                raise OSError(28, "ENOSPC")

    def test_timeout_is_unknown(self):
        self.assertEqual(self.run_prompt(0, raises=subprocess.TimeoutExpired("herdr", 30))[0], "unknown")


if __name__ == "__main__":
    unittest.main()
