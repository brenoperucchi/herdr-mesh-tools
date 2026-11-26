"""F1: formulario de selecao do Claude Code lido como rascunho humano (herdr-can-send saia 1, nao 2).

Caso real medido em 2026-11-26 (Claude Code 2.1.332, AskUserQuestion): o Herdr marca o agent como `blocked`
(regra live_blocked_form), mas a linha do cursor da opcao comeca com o mesmo `❯` da caixa de composicao, entao
`classify_composition` devolvia ("humano", "1. A") e o can-send saia com codigo 1. Esperado: codigo 2 (dialogo).
"""
import os
import sys
import unittest
from unittest import mock

BIN_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin")
if BIN_DIR not in sys.path:
    sys.path.insert(0, BIN_DIR)

import _herdr_dispatch as core  # noqa: E402

REAL_DIALOG = (
    "─" * 60 + "\n"
    " ☐ Escolha\n"
    "Escolha A ou B.\n"
    "❯ 1. A\n"
    "     Escolher a opção A.\n"
    "  2. B\n"
    "     Escolher a opção B.\n"
    "  3. Type something.\n"
    + "─" * 60 + "\n"
    "  4. Chat about this\n"
    "\n"
    "Enter to select · ↑/↓ to navigate · Esc to cancel\n"
)
IDLE_AFTER_ANSWER = (
    "● Escolhido: A\n"
    "─" * 60 + "\n"
    "❯ \n"
    + "─" * 60 + "\n"
    "  ⏵⏵ bypass permissions on (shift+tab to cycle)\n"
)
OLD_FOOTER_IN_SCROLLBACK = (
    "Enter to select · ↑/↓ to navigate · Esc to cancel\n"
    + "● resposta registrada\n" * 12
    + "❯ \n"
    + "  ⏵⏵ bypass permissions on (shift+tab to cycle)\n"
)


def _run_returning(screen):
    def fake(args, **kw):
        out = screen
        if "--lines" in args:  # honour --lines like the real CLI (last N lines)
            out = "\n".join(screen.splitlines()[-int(args[args.index("--lines") + 1]):]) + "\n"
        return mock.Mock(returncode=0, stderr="", stdout=out)
    return fake


class SelectionDialogTests(unittest.TestCase):
    def test_real_dialog_is_dialog_not_human_draft(self):
        with mock.patch.object(core.subprocess, "run", side_effect=_run_returning(REAL_DIALOG)):
            tipo, texto, motivo = core.classify_composition("wQ:pP")
        self.assertEqual(tipo, "dialogo", (tipo, texto, motivo))
        self.assertEqual(texto, "")

    def test_busy_check_reports_dialog(self):
        with mock.patch.object(core.subprocess, "run", side_effect=_run_returning(REAL_DIALOG)):
            suspeito, motivo = core.pane_looks_busy_with_human_input("wQ:pP")
        self.assertTrue(suspeito)
        self.assertIn("seleção", motivo)

    def test_footer_in_old_scrollback_does_not_arm(self):
        with mock.patch.object(core.subprocess, "run", side_effect=_run_returning(OLD_FOOTER_IN_SCROLLBACK)):
            tipo, _, _ = core.classify_composition("wQ:pP")
        self.assertNotEqual(tipo, "dialogo")

    def test_empty_box_after_answer_is_not_dialog(self):
        with mock.patch.object(core.subprocess, "run", side_effect=_run_returning(IDLE_AFTER_ANSWER)):
            tipo, _, _ = core.classify_composition("wQ:pP")
        self.assertIn(tipo, ("vazia", "placeholder", "sugestao"))

    def test_human_draft_still_detected(self):
        screen = "● ok\n" + "─" * 60 + "\n❯ rascunho do humano\n" + "─" * 60 + "\n  ⏵⏵ bypass permissions on\n"
        with mock.patch.object(core.subprocess, "run", side_effect=_run_returning(screen)), \
             mock.patch.object(core, "_compose_chrome_verdict", return_value=(False, "m")):
            tipo, texto, _ = core.classify_composition("wQ:pP")
        self.assertEqual(tipo, "humano")
        self.assertEqual(texto, "rascunho do humano")


QUOTED_FOOTER_AT_END = (
    "● Para abrir o formulário o Claude mostra a linha abaixo:\n"
    "Enter to select · ↑/↓ to navigate · Esc to cancel\n"
)
MULTILINE_DRAFT_CITING_FOOTER = (
    "● ok\n" + "─" * 60 + "\n"
    "❯ Preciso que você explique\n"
    "  o rodapé Enter to select · ↑/↓ to navigate · Esc to cancel\n"
    + "─" * 60 + "\n  ⏵⏵ bypass permissions on\n"
)
WRAPPED_FOOTER = REAL_DIALOG.replace(
    "Enter to select · ↑/↓ to navigate · Esc to cancel\n", "Enter to select · ↑/↓ to navigate ·\nEsc to cancel\n")
CONFIRM_FOOTER = REAL_DIALOG.replace("Enter to select", "Enter to confirm")
NAMED_SESSION_SEPARATOR = REAL_DIALOG + "─" * 60 + "\n"


class SelectionDialogStructureTests(unittest.TestCase):
    def _tipo(self, screen):
        with mock.patch.object(core.subprocess, "run", side_effect=_run_returning(screen)), \
             mock.patch.object(core, "_compose_chrome_verdict", return_value=(False, "m")):
            return core.classify_composition("wQ:pP")[0]

    def test_quoted_footer_alone_is_not_dialog(self):
        self.assertNotEqual(self._tipo(QUOTED_FOOTER_AT_END), "dialogo")

    def test_multiline_draft_citing_footer_stays_human(self):
        self.assertEqual(self._tipo(MULTILINE_DRAFT_CITING_FOOTER), "humano")

    def test_variants_of_the_real_form_are_dialogs(self):
        for nome, tela in (("wrapped", WRAPPED_FOOTER), ("confirm", CONFIRM_FOOTER),
                           ("named-session separator", NAMED_SESSION_SEPARATOR)):
            with self.subTest(nome):
                self.assertEqual(self._tipo(tela), "dialogo")

    def test_headless_check_still_refuses_the_real_form(self):
        with mock.patch.object(core.subprocess, "run", side_effect=_run_returning(REAL_DIALOG)):
            suspeito, _ = core.pane_looks_busy_with_human_input("wQ:pP", check_composition=False)
        self.assertTrue(suspeito)

    def test_headless_check_ignores_quoted_footer(self):
        with mock.patch.object(core.subprocess, "run", side_effect=_run_returning(QUOTED_FOOTER_AT_END)):
            suspeito, _ = core.pane_looks_busy_with_human_input("wQ:pP", check_composition=False)
        self.assertFalse(suspeito)


BIG_FORM = (
    "─" * 60 + "\n ☐ Escolha\nEscolha uma das quatro:\n"
    "❯ 1. A\n" + "".join(f"     descrição {k}\n  {k}. X{k}\n" for k in range(2, 5)) +
    "     mais uma linha\n     e outra\n     e outra\n" + "─" * 60 + "\n  5. Chat about this\n\n"
    "Enter to select · ↑/↓ to navigate · Esc to cancel\n"
)
NUMBERED_DRAFT_QUOTING_FOOTER = (
    "● ok\n" + "─" * 60 + "\n"
    "❯ 1. Explique esta interface\n"
    "  e o rodapé Enter to select · ↑/↓ to navigate · Esc to cancel\n"
    + "─" * 60 + "\n  ⏵⏵ bypass permissions on\n"
)
ANSWERED_FORM_THEN_EMPTY_BOX = (
    REAL_DIALOG + "● Resposta registrada\n" + "─" * 60 + "\n❯ \n" + "─" * 60 + "\n  ⏵⏵ bypass permissions on\n"
)


class SelectionDialogRound3Tests(unittest.TestCase):
    def test_big_form_beyond_12_lines_is_seen_by_headless_check(self):
        with mock.patch.object(core.subprocess, "run", side_effect=_run_returning(BIG_FORM)):
            suspeito, _ = core.pane_looks_busy_with_human_input("wQ:pP", check_composition=False)
        self.assertTrue(suspeito)

    def test_big_form_is_dialog_for_can_send_and_exec_check(self):
        with mock.patch.object(core.subprocess, "run", side_effect=_run_returning(BIG_FORM)):
            self.assertEqual(core.classify_composition("wQ:pP")[0], "dialogo")
            self.assertTrue(core.pane_looks_busy_with_human_input("wQ:pP")[0])

    def test_numbered_draft_quoting_footer_stays_human(self):
        with mock.patch.object(core.subprocess, "run", side_effect=_run_returning(NUMBERED_DRAFT_QUOTING_FOOTER)), \
             mock.patch.object(core, "_compose_chrome_verdict", return_value=(False, "m")):
            self.assertEqual(core.classify_composition("wQ:pP")[0], "humano")
            self.assertFalse(core.pane_looks_busy_with_human_input("wQ:pP", check_composition=False)[0])

    def test_answered_form_followed_by_empty_box_is_not_dialog(self):
        with mock.patch.object(core.subprocess, "run", side_effect=_run_returning(ANSWERED_FORM_THEN_EMPTY_BOX)):
            self.assertNotEqual(core.classify_composition("wQ:pP")[0], "dialogo")


CURSOR_ON_LAST_OPTION = REAL_DIALOG.replace("❯ 1. A", "  1. A").replace("  3. Type something.", "❯ 3. Type something.")
TWO_ITEM_DRAFT_QUOTING_FOOTER = (
    "● ok\n" + "─" * 60 + "\n"
    "❯ 1. primeiro item\n  2. segundo item\n  Enter to select · ↑/↓ to navigate · Esc to cancel\n"
    + "─" * 60 + "\n  ⏵⏵ bypass permissions on\n"
)


class SelectionDialogRound4Tests(unittest.TestCase):
    def test_cursor_on_last_option_is_dialog(self):
        with mock.patch.object(core.subprocess, "run", side_effect=_run_returning(CURSOR_ON_LAST_OPTION)):
            self.assertEqual(core.classify_composition("wQ:pP")[0], "dialogo")

    def test_two_item_draft_quoting_footer_stays_human(self):
        with mock.patch.object(core.subprocess, "run", side_effect=_run_returning(TWO_ITEM_DRAFT_QUOTING_FOOTER)), \
             mock.patch.object(core, "_compose_chrome_verdict", return_value=(False, "m")):
            self.assertEqual(core.classify_composition("wQ:pP")[0], "humano")
            self.assertFalse(core.pane_looks_busy_with_human_input("wQ:pP", check_composition=False)[0])


if __name__ == "__main__":
    unittest.main()
