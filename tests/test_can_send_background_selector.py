"""F2: seletor de agentes em segundo plano do Claude Code lido como rascunho humano (herdr-can-send saia 1, nao 2).

Tela REAL capturada em 2026-11-26 13:02 do pane de um agent com subagente rodando (trecho final; a descricao da
tarefa foi trocada por texto generico). A caixa de composicao esta vazia; o seletor aparece ABAIXO dela e a linha do
cursor `❯ ● main` foi lida como rascunho ("● main"). Esperado: dialogo (codigo 2).
"""
import os
import sys
import unittest
from unittest import mock

BIN_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin")
if BIN_DIR not in sys.path:
    sys.path.insert(0, BIN_DIR)

import _herdr_dispatch as core  # noqa: E402

RULE = "─" * 120
REAL_SELECTOR = (
    "  - Mandei as correções ao subagente e sigo a rodada.\n"
    + " " * 68 + "new task? /clear to save 119.9k tokens · Update available · run mise upgrade claude\n"
    + RULE + "\n❯\n" + RULE + "\n"
    "  ↑/↓ to select\n"
    "\n"
    "❯ ● main\n"
    "  ◯ general-purpose  Aguardando tarefa de teste" + " " * 60 + "9h 5m 6s · ↓ 286.6k tokens\n"
)
EMPTY_BOX_NO_SELECTOR = (
    "  - resposta anterior\n" + RULE + "\n❯\n" + RULE + "\n  ⏵⏵ bypass permissions on (shift+tab to cycle)\n"
)
DRAFT_THEN_SELECTOR_TEXT_IN_REPLY = (
    "● Para escolher um agente use ↑/↓ to select e depois Enter.\n" + RULE + "\n❯ rascunho do humano\n" + RULE
    + "\n  ⏵⏵ bypass permissions on\n"
)


def _run(screen):
    def fake(args, **kw):
        out = screen
        if "--lines" in args:
            out = "\n".join(screen.splitlines()[-int(args[args.index("--lines") + 1]):]) + "\n"
        return mock.Mock(returncode=0, stderr="", stdout=out)
    return fake


class BackgroundSelectorTests(unittest.TestCase):
    def test_real_selector_is_dialog_not_human_draft(self):
        with mock.patch.object(core.subprocess, "run", side_effect=_run(REAL_SELECTOR)):
            tipo, texto, motivo = core.classify_composition("wQ:pP")
        self.assertEqual(tipo, "dialogo", (tipo, texto, motivo))
        self.assertEqual(texto, "")

    def test_busy_check_reports_selector_for_exec_and_headless(self):
        with mock.patch.object(core.subprocess, "run", side_effect=_run(REAL_SELECTOR)):
            for check in (True, False):
                with self.subTest(check_composition=check):
                    suspeito, motivo = core.pane_looks_busy_with_human_input("wQ:pP", check_composition=check)
                    self.assertTrue(suspeito)
                    self.assertIn("seletor", motivo)

    def test_empty_box_without_selector_is_not_dialog(self):
        with mock.patch.object(core.subprocess, "run", side_effect=_run(EMPTY_BOX_NO_SELECTOR)):
            self.assertIn(core.classify_composition("wQ:pP")[0], ("vazia", "placeholder", "sugestao"))

    def test_human_draft_with_footer_text_in_a_reply_stays_human(self):
        with mock.patch.object(core.subprocess, "run", side_effect=_run(DRAFT_THEN_SELECTOR_TEXT_IN_REPLY)), \
             mock.patch.object(core, "_compose_chrome_verdict", return_value=(False, "m")):
            self.assertEqual(core.classify_composition("wQ:pP")[0], "humano")


MOVED_CURSOR = REAL_SELECTOR.replace("❯ ● main", "  ● main").replace("  ◯ general-purpose", "❯ ◯ general-purpose")
WRAPPED_DETAIL = REAL_SELECTOR.replace("  9h 5m 6s", "\n      9h 5m 6s")
QUOTED_SELECTOR_WITHOUT_BOX = (
    "● Exemplo do seletor:\n  ↑/↓ to select\n\n❯ ● main\n  ◯ general-purpose  tarefa\n"
)
SEVEN_ROWS_LAST_CURSOR = (
    REAL_SELECTOR.split("❯ ● main")[0] + "  ● main\n" + "".join(f"  ◯ agente-{k}  tarefa {k}\n" for k in range(5))
    + "❯ ◯ agente-5  tarefa 5\n"
)


class BackgroundSelectorRound2Tests(unittest.TestCase):
    def _classify(self, screen):
        with mock.patch.object(core.subprocess, "run", side_effect=_run(screen)), \
             mock.patch.object(core, "_compose_chrome_verdict", return_value=(False, "m")):
            return core.classify_composition("wQ:pP")

    def test_cursor_on_any_row_is_still_dialog(self):
        for nome, tela in (("moved", MOVED_CURSOR), ("last of seven", SEVEN_ROWS_LAST_CURSOR),
                           ("wrapped detail", WRAPPED_DETAIL)):
            with self.subTest(nome):
                self.assertEqual(self._classify(tela)[0], "dialogo")

    def test_quoted_selector_without_compose_frame_is_not_dialog(self):
        self.assertNotEqual(self._classify(QUOTED_SELECTOR_WITHOUT_BOX)[0], "dialogo")
        with mock.patch.object(core.subprocess, "run", side_effect=_run(QUOTED_SELECTOR_WITHOUT_BOX)):
            self.assertFalse(core.pane_looks_busy_with_human_input("wQ:pP", check_composition=False)[0])

    def test_motivo_is_the_stable_marker(self):
        self.assertEqual(self._classify(REAL_SELECTOR)[2], core.BG_SELECTOR_MOTIVO)


DRAFT_AFTER_LIST = REAL_SELECTOR + "    › human draft\n"
OTHER_MENU = REAL_SELECTOR.replace("↑/↓ to select", "↑/↓ to select a permission mode").replace(
    "● main", "● Ask every time").replace("◯ general-purpose  Aguardando tarefa de teste", "◯ Allow once")
MARKER_IN_DESCRIPTION = REAL_SELECTOR.replace("Aguardando tarefa de teste", "Review the do you trust confirmation")


class BackgroundSelectorRound3Tests(unittest.TestCase):
    def _classify(self, screen):
        with mock.patch.object(core.subprocess, "run", side_effect=_run(screen)), \
             mock.patch.object(core, "_compose_chrome_verdict", return_value=(False, "m")):
            return core.classify_composition("wQ:pP")

    def test_draft_after_the_list_is_not_the_selector(self):
        self.assertNotEqual(self._classify(DRAFT_AFTER_LIST)[2], core.BG_SELECTOR_MOTIVO)
        with mock.patch.object(core.subprocess, "run", side_effect=_run(DRAFT_AFTER_LIST)):
            self.assertFalse(core.pane_looks_busy_with_human_input("wQ:pP", check_composition=False)[0])

    def test_other_menu_footer_is_not_the_selector(self):
        self.assertNotEqual(self._classify(OTHER_MENU)[2], core.BG_SELECTOR_MOTIVO)

    def test_generic_marker_inside_the_description_keeps_the_selector(self):
        tipo, _, motivo = self._classify(MARKER_IN_DESCRIPTION)
        self.assertEqual((tipo, motivo), ("dialogo", core.BG_SELECTOR_MOTIVO))


OPERATOR_CONTINUATION = REAL_SELECTOR.replace(
    "Aguardando tarefa de teste", "Review values\n      >= 100\n     ")
MARKER_LINE_BEFORE_BOX = REAL_SELECTOR.replace(
    RULE + "\n❯\n", "Do you trust the contents of this directory?\n" + RULE + "\n❯\n", 1)  # right above the frame (inside the last 8 lines)
MARKER_LINE_AFTER_LIST = REAL_SELECTOR + "      Do you trust the contents of this directory?\n"


class BackgroundSelectorRound4Tests(unittest.TestCase):
    def _classify(self, screen):
        with mock.patch.object(core.subprocess, "run", side_effect=_run(screen)), \
             mock.patch.object(core, "_compose_chrome_verdict", return_value=(False, "m")):
            return core.classify_composition("wQ:pP")

    def test_operator_starting_a_wrapped_detail_keeps_the_selector(self):
        self.assertEqual(self._classify(OPERATOR_CONTINUATION)[2], core.BG_SELECTOR_MOTIVO)
        with mock.patch.object(core.subprocess, "run", side_effect=_run(OPERATOR_CONTINUATION)):
            self.assertTrue(core.pane_looks_busy_with_human_input("wQ:pP", check_composition=False)[0])

    def test_prompt_glyph_continuations_are_still_rejected(self):
        for g in ("›", "❯", ">"):
            with self.subTest(glyph=g):
                tela = REAL_SELECTOR + f"    {g} human draft\n"
                self.assertNotEqual(self._classify(tela)[2], core.BG_SELECTOR_MOTIVO)

    def test_marker_outside_the_description_keeps_generic_refusal(self):
        for nome, tela in (("before box", MARKER_LINE_BEFORE_BOX), ("after list", MARKER_LINE_AFTER_LIST)):
            with self.subTest(nome):
                tipo, _, motivo = self._classify(tela)
                self.assertEqual(tipo, "dialogo")
                self.assertIn("marcador", motivo)


OLD_MARKER_11TH_LINE = REAL_SELECTOR.replace(
    "  - Mandei as correções ao subagente e sigo a rodada.\n",
    "Do you trust the contents of this directory? (já resolvido)\n" + "  linha de resposta\n" * 3)


class BackgroundSelectorRound5Tests(unittest.TestCase):
    def test_old_marker_in_history_does_not_remove_the_selector_subtype(self):
        with mock.patch.object(core.subprocess, "run", side_effect=_run(OLD_MARKER_11TH_LINE)), \
             mock.patch.object(core, "_compose_chrome_verdict", return_value=(False, "m")):
            tipo, _, motivo = core.classify_composition("wQ:pP")
        self.assertEqual((tipo, motivo), ("dialogo", core.BG_SELECTOR_MOTIVO))
        pos = OLD_MARKER_11TH_LINE.splitlines()
        marker_from_end = len(pos) - next(i for i, l in enumerate(pos) if "do you trust" in l.lower())
        self.assertGreater(marker_from_end, 8)  # guards the fixture: the citation is outside the last 8 lines


def _marker_at_physical_position_from_end(n, trailing_blank=False):
    """REAL_SELECTOR with the quoted marker line placed so it is the n-th physical line from the end."""
    lines = REAL_SELECTOR.splitlines()
    if trailing_blank:
        lines.append("")
    lines.insert(len(lines) - (n - 1), "Do you trust the contents of this directory? (já resolvido)")
    return "\n".join(lines) + "\n"


class BackgroundSelectorRound6Tests(unittest.TestCase):
    def _classify(self, screen):
        with mock.patch.object(core.subprocess, "run", side_effect=_run(screen)), \
             mock.patch.object(core, "_compose_chrome_verdict", return_value=(False, "m")):
            return core.classify_composition("wQ:pP")

    def test_marker_on_the_8th_line_from_the_end_keeps_the_generic_refusal(self):
        for blank in (False, True):
            with self.subTest(trailing_blank=blank):
                tela = _marker_at_physical_position_from_end(8, blank)
                self.assertIn("marcador", self._classify(tela)[2])

    def test_marker_on_the_9th_line_from_the_end_keeps_the_selector(self):
        for blank in (False, True):
            with self.subTest(trailing_blank=blank):
                tela = _marker_at_physical_position_from_end(9, blank)
                self.assertEqual(self._classify(tela)[2], core.BG_SELECTOR_MOTIVO)


class SubtipoJsonTests(unittest.TestCase):
    def _json(self, screen):
        import io, json, importlib.util
        from importlib.machinery import SourceFileLoader
        loader = SourceFileLoader("can_send_f2", os.path.join(BIN_DIR, "herdr-can-send"))
        mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(mod)
        info = {"pane_id": "wQ:pP", "name": "x"}
        buf = io.StringIO()
        with mock.patch.object(mod, "resolver", return_value=info), \
             mock.patch.object(mod.core, "effective_status", return_value="working"), \
             mock.patch.object(mod.core, "pane_shell_signal", return_value=None), \
             mock.patch.object(mod.core.subprocess, "run", side_effect=_run(screen)), \
             mock.patch.object(sys, "argv", ["herdr-can-send", "x", "--json"]), \
             mock.patch.object(sys, "stdout", buf):
            with self.assertRaises(SystemExit):
                mod.main()
        return json.loads(buf.getvalue())

    def test_selector_json_has_dialog_kind_and_code_2(self):
        d = self._json(REAL_SELECTOR)
        self.assertEqual((d["codigo"], d["tipo_caixa"], d.get("dialog_kind")),
                         (2, "dialogo", "background_agent_selector"))
        self.assertNotIn("subtipo", d)  # transition alias removed on 2026-11-27

    def test_other_cases_have_no_subtipo(self):
        d = self._json(EMPTY_BOX_NO_SELECTOR)
        self.assertNotIn("subtipo", d)
        self.assertNotIn("dialog_kind", d)


if __name__ == "__main__":
    unittest.main()
