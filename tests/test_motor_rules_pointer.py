"""Regra motriz (pedido do Breno, 2026-11-23): todo agent criado, trocado, reiniciado ou recuperado
le o arquivo de regras motrizes. O reforco de papel carrega so um ponteiro curto; o caminho vem de
uma constante unica."""
import glob
import importlib.util
import os
import sys
import unittest
from importlib.machinery import SourceFileLoader
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN = os.path.join(ROOT, "bin")
sys.path.insert(0, BIN)
import _herdr_dispatch as core  # noqa: E402


def _load(script):
    loader = SourceFileLoader("mrp_" + script.replace("-", "_"), os.path.join(BIN, script))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class PointerInReinforcementTests(unittest.TestCase):
    def test_ponteiro_em_todos_os_papeis_com_o_caminho_da_constante(self):
        for name in ("x-exec", "x-rev-1", "x-rev-2", "x-scout", "coordenador"):
            p = core.role_reinforcement_prompt(name, "x", "/tmp/x", [])
            self.assertIn(core.MOTOR_RULES_POINTER, p, name)
            self.assertIn(core.MOTOR_RULES_PATH, p, name)

    def test_space_enxuto_e_hidratacao_de_exec_tambem(self):
        self.assertIn(core.MOTOR_RULES_POINTER, core.role_reinforcement_prompt("x-exec", "x", "/tmp/x", [], lean=True))
        self.assertIn(core.MOTOR_RULES_POINTER, core.exec_hydration_prompt("x-exec", "x", "/tmp/x", []))

    def test_caminho_vem_da_constante(self):
        with mock.patch.object(core, "MOTOR_RULES_POINTER", "PONTEIRO-DE-TESTE"):
            self.assertIn("PONTEIRO-DE-TESTE", core.role_reinforcement_prompt("x-exec", "x", "/tmp/x", []))
        self.assertTrue(os.path.isabs(core.MOTOR_RULES_PATH))
        self.assertIn(core.MOTOR_RULES_PATH, core.MOTOR_RULES_POINTER)

    def test_literal_do_caminho_so_existe_na_definicao_da_constante(self):
        for path in glob.glob(os.path.join(BIN, "*")):
            if not os.path.isfile(path) or path.endswith((".pyc", ".bak")) or ".backup" in path:
                continue
            try:
                text = open(path, encoding="utf-8").read()
            except (UnicodeDecodeError, OSError):
                continue
            n = text.count(core.MOTOR_RULES_PATH)
            self.assertEqual(n, 1 if path.endswith("_herdr_dispatch.py") else 0, path)

    def test_ponteiro_curto_e_afirma_o_essencial(self):
        self.assertLessEqual(len(core.MOTOR_RULES_POINTER.splitlines()), 4)
        self.assertLess(len(core.MOTOR_RULES_POINTER), 500)
        for fragment in ("Regra motriz mandatória", "leia agora", "sempre em inglês",
                         "a URL é sempre o estado da página", "qualquer stack"):
            self.assertIn(fragment, core.MOTOR_RULES_POINTER)


class DeliverPointerTests(unittest.TestCase):
    def test_envia_so_o_ponteiro_depois_de_esperar_o_agent_assentar(self):
        order = []
        with mock.patch.object(core, "wait_quiescent", lambda n, **k: order.append(("wait", n))), \
             mock.patch.object(core, "api", lambda *a: order.append(a)):
            self.assertEqual(core.deliver_motor_rules_pointer("x-exec"), (True, None))
        self.assertEqual(order, [("wait", "x-exec"), ("agent", "prompt", "x-exec", core.MOTOR_RULES_POINTER)])

    def test_recusa_da_guarda_nunca_levanta(self):
        def refuse(*a):
            raise core.DeliveryRefusedError("herdr-can-send x-exec: código 1")
        with mock.patch.object(core, "wait_quiescent", lambda *a, **k: None), mock.patch.object(core, "api", refuse):
            ok, detail = core.deliver_motor_rules_pointer("x-exec")
        self.assertFalse(ok)
        self.assertIn("código 1", detail)


class RestartAndSwapTests(unittest.TestCase):
    def test_restart_so_reenvia_o_ponteiro_quando_o_reforco_nao_foi_reenviado(self):
        restart = _load("herdr-agent-restart")
        with mock.patch.object(restart.core, "deliver_motor_rules_pointer", return_value=(True, None)) as d:
            self.assertIsNone(restart.ponteiro_pos_restart("x-exec", "done"))  # reforco inteiro ja foi
            d.assert_not_called()
            for status in (None, "has_session", "skipped", "failed", "stubbed"):
                self.assertEqual(restart.ponteiro_pos_restart("x-exec", status), (True, None), status)
            self.assertEqual(d.call_count, 5)
            d.assert_called_with("x-exec")

    def test_swap_entrega_o_ponteiro_junto_do_handoff(self):
        swap = _load("herdr-swap")
        prompt = swap._handoff_prompt("/tmp/handoff.md")
        self.assertIn(swap.core.MOTOR_RULES_POINTER, prompt)
        self.assertIn("HERDR_HANDOFF_READ_OK", prompt)


if __name__ == "__main__":
    unittest.main()
