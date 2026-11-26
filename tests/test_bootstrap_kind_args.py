"""Kind e args de um papel tem que combinar no herdr-bootstrap.

Regressao real (2026-09-12): cinco execs foram migrados de Claude pra Codex ao
vivo com herdr-swap, e SPACES ficou pra tras declarando ("x-exec", "claude",
EXEC_ARGS). Rodar o bootstrap teria recriado os cinco em Claude/Sonnet e
desfeito a migracao em silencio -- sem erro, sem aviso, so o mesh voltando
sozinho pra conta errada.

O teste nao sabe qual kind cada exec DEVE ter (isso e' decisao do usuario); ele
so garante que kind e args nao se contradigam, que e' a forma que o erro tomou.
"""

import importlib.util
import os
import unittest
from importlib.machinery import SourceFileLoader
from unittest import mock

BIN_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin")


def _load(name):
    path = os.path.join(BIN_DIR, name)
    loader = SourceFileLoader(name.replace("-", "_"), path)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


boot = _load("herdr-bootstrap")

# Flags que so existem numa CLI. `--effort` e' do Claude Code; `-c chave=valor`
# e' do Codex. Passar um pro outro nao da erro visivel: a CLI ignora ou trata
# como prompt, e o agent sobe com o modelo/effort default -- exatamente o tipo
# de silencio que este teste existe pra quebrar.
SO_CLAUDE = {"--effort"}
SO_CODEX = {"-c"}


KINDS = {"claude", "codex"}


def _papeis():
    """Todos os (nome, kind, args) declarados em SPACES.

    As tuplas de SPACES nao tem aridade fixa -- llm-gateway carrega um 5o campo
    (override de slug, uma str). Filtrar por FORMA em vez de por posicao: so
    tupla de 3 cujo [1] e' um kind conhecido. Iterar cru por space[2:] fazia a
    str virar tres caracteres e o teste falhava com 'l nao pina --model'.
    """
    for space in boot.SPACES:
        for entrada in space[2:]:
            if not isinstance(entrada, tuple) or len(entrada) != 3:
                continue
            nome, kind, args = entrada
            if kind not in KINDS:
                continue
            yield nome, kind, list(args or [])


def _modelo(args):
    for i, arg in enumerate(args):
        if arg == "--model" and i + 1 < len(args):
            return args[i + 1]
        if arg.startswith("--model="):
            return arg.split("=", 1)[1]
    return None


def _modelo_canonico(modelo):
    return {
        "opus": "opus-5",
    }.get(modelo, modelo)


def _papel(nome):
    if nome.endswith("-rev-1") or nome.endswith("-rev"):
        return "rev-1"
    if nome.endswith("-rev-2"):
        return "rev-2"
    if nome.endswith("-scout"):
        return "scout"
    if nome.endswith("-exec"):
        return "exec"
    return None


class BootstrapKindArgsTests(unittest.TestCase):
    def test_role_reinforcement_uses_slug_not_workspace_label(self):
        prompts = []

        def fake_run(*args):
            if args[:2] == ("agent", "prompt"):
                prompts.append(args[2:])
            return {}

        with mock.patch.object(boot, "run", side_effect=fake_run), \
             mock.patch.object(boot.startup, "finish_start", return_value=False), \
             mock.patch.object(boot.trust, "ensure_trusted", return_value={"status":"already_trusted"}):
            boot.start_agent_with_role(
                "wX:p1", "herdr-sim-rev-2", "claude", [],
                "herdr-sim", "/home/brenoperucchi/Devs/herdr-simulation", [],
            )
        self.assertEqual(len(prompts), 1)
        self.assertIn("no space `herdr-sim`", prompts[0][1])
        self.assertNotIn("no space `herdr-simulation`", prompts[0][1])

    def test_nenhum_papel_mistura_flags_de_cli(self):
        for nome, kind, args in _papeis():
            with self.subTest(papel=nome, kind=kind):
                usadas = {a for a in args if a.startswith("-")}
                if kind == "claude":
                    self.assertFalse(usadas & SO_CODEX,
                                     f"{nome} e' claude mas usa flag do Codex: {usadas & SO_CODEX}")
                elif kind == "codex":
                    self.assertFalse(usadas & SO_CLAUDE,
                                     f"{nome} e' codex mas usa flag do Claude: {usadas & SO_CLAUDE}")

    def test_todo_papel_usa_modelo_permitido_pela_matriz(self):
        """A matriz normativa valida somente o modelo por papel.

        Sem excecoes: o `llm-scout` deixou de ser um perfil manual (gpt-5.6-sol/xhigh) em
        2026-10-05, por decisao do owner, e segue o padrao da tabela como os demais.
        """
        for nome, kind, args in _papeis():
            with self.subTest(papel=nome):
                papel = _papel(nome)
                self.assertIsNotNone(papel, nome)
                modelo = _modelo_canonico(_modelo(args))
                self.assertIn(modelo, boot.ALLOWED_MODELS_BY_ROLE[papel],
                              f"{nome} usa modelo fora da matriz: {modelo}")

    def test_reasoning_args_nao_criam_uma_segunda_dimensao_de_modelo(self):
        """O effort pode variar sem tornar o modelo fora da matriz."""
        for nome, _kind, args in _papeis():
            papel = _papel(nome)
            modelo = _modelo_canonico(_modelo(args))
            self.assertIn(modelo, boot.ALLOWED_MODELS_BY_ROLE[papel])

    def test_vigia_e_analysis_producer_nao_divergem_quando_coexistem(self):
        """Achado r174/rev-2, P2: vigia (hospedagem) e analysis_producer (declaracao
        do produtor da U10, options.analysis_producer) sao chaves distintas pro
        mesmo papel. Hoje analysis_producer nao esta no bootstrap ativo (so no
        candidato .herdr/u10-vigia-targets-20261117-1300/), entao este teste passa
        vazio aqui -- mas trava qualquer adocao futura que junte as duas sem
        reconciliar o nome."""
        for space in boot.SPACES:
            options = space[5] if len(space) > 5 and isinstance(space[5], dict) else {}
            vigia = options.get("vigia")
            producer = options.get("analysis_producer")
            if vigia is not None and producer is not None:
                self.assertEqual(vigia["name"], producer["name"],
                                 f"{space[0]}: vigia.name diverge de analysis_producer.name")


if __name__ == "__main__":
    unittest.main()
