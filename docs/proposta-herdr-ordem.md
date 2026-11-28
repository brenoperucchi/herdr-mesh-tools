# Proposta: herdr-ordem (ordem do Breno no console)

Status: proposta aprovada pelo Breno em 27/11/2026 (23:31) para a F-ordem-1; implementada em candidato local, em revisao.
Autor: herdr-mesh-tools-exec. Pedido do coordenador (23:30), a partir do pedido do Breno de 23:17.

## O que a F-ordem-1 entrega (vale sobre o resto do documento onde houver diferenca)

- Comandos: `herdr-ordem [--espera SEG] <agent> "texto"`, `herdr-ordem verify <id>`,
  `herdr-ordem reentregar <id> [--espera SEG] [--confirmo-nao-chegou SEQ]`, `herdr-ordem pendentes`.
- Sem `--interromper` (o Breno decidiu "depois") e sem `--fila-so`.
- **Sem fila do herdr-message.** O `herdr-message` so aceita remetente provado como agent, e o console nao e agent.
  Para os codigos 1, 2, 3 (blocked) e 4 do `herdr-can-send`, a ordem fica **retida** no registro e o recibo e `retida`.
  Nao ha retomada automatica: `--espera` insiste no console ate a caixa liberar, e `reentregar` tenta de novo. Fila
  automatica depende de dar ao `herdr-message` um remetente "console" (fatia propria, decisao do Breno).
- Entrega uma vez so: a tentativa e registrada antes do `agent prompt`, sob lock. Se o envio estoura o tempo ou o recibo
  nao e valido, o estado e `incerto` e so `reentregar --confirmo-nao-chegou SEQ` (depois de olhar o pane) reabre.
- A decisao (`DECISAO-BRENO-<data>-<hora>-<agent>-<id8>.txt`), o registro (`registry.jsonl`, hash encadeado) e as travas
  ficam em `~/.local/state/herdr-ordem/` (ou `HERDR_ORDEM_STATE`), modo 0600/0700.
- A marca e o `verify` dizem "registrada pelo herdr-ordem no console; o registro e gravavel por qualquer processo do
  usuario; nao e assinatura". O `verify` devolve `registered` e `proof_self_declared`, e `target_matches` (False quando
  quem verifica e outro agent: sai com codigo 5). Texto e alvo canonicos vem do registro: o destinatario compara com a
  mensagem recebida antes de agir; `verify` atesta existencia e integridade do registro lido, nao a mensagem.
- Onde roda: num pane do Herdr sem agent ou num terminal gráfico (foot, alacritty, kitty, ghostty...) cujo executável
  real confere e que esteja logo abaixo do lançador de sessão (Hyprland, start-hyprland, systemd). Dentro de tmux a
  ancestralidade não chega ao terminal e a recusa é esperada: aceitar `tmux: server` reabriria o duplo fork.
- Identidade do alvo: nome, pane, workspace, terminal, sessão e rota = socket efetivo do servidor (sessão explícita, inclusive `default`, ignora o socket herdado; `default` e o
  acesso direto ao socket padrão são a mesma rota; o nome da sessão é só diagnóstico; outro servidor recusa com
  `route_changed`). A rota segue o resolvedor do Herdr (`XDG_CONFIG_HOME` presente manda, senão `HOME/.config/herdr`); ambiente que o
  Herdr resolveria de forma dependente do diretório atual (`XDG_CONFIG_HOME` ou `HERDR_SOCKET_PATH` vazios ou relativos, `HOME`
  ausente, nome de sessão inválido) é recusado, nunca trocado pelo padrão. O `verify`
  compara nome, pane, workspace e sessão. A confirmação `--confirmo-nao-chegou SEQ` vale só para a tentativa de seq SEQ (o recibo `uncertain` e `pendentes`
  mostram o número); se já existe tentativa mais nova, recusa e mostra a atual. Antes de gravar a confirmação o comando
  confere o vínculo e a rota do alvo; de outro servidor, nada é alterado. Sem sessão (Codex antes do primeiro turno) a ordem é
  recusada; espere o primeiro turno e emita de novo. `verify` só dá `target_matches: true` com nome e sessão iguais;
  outra geração do mesmo papel não herda a ordem.
- Só os códigos `agent_blocked`, `agent_not_found` e `pane_not_found` do `herdr agent prompt` contam como recusa anterior
  ao envio. Qualquer outro erro deixa a ordem `incerta`. Confirmar "não chegou" é recusado enquanto a tentativa está
  viva (trava por ordem). A reserva por pane é a mesma do `herdr-message`, e a guarda roda de novo sob ela.
- Chaves JSON de saída em inglês (`receipt`: `submitted|held|uncertain|refused`, `target`, `reason`, `next`).
- Fora desta fatia: `--confirmo` para ordem destrutiva, alerta de gravacao fora do console, lista do vigia de ordens
  nunca verificadas, hook de leitura, origem nativa no Herdr.
- A rota (`--session`) e a mesma na prova, na guarda e no envio; o alvo (nome, pane, workspace, sessao) e gravado antes
  do desafio e revalidado antes do prompt. Troca de agent depois da emissao recusa; emita ordem nova.

---

## 1. O problema, em dois defeitos separados

1. **Autoridade relatada não vale.** O llm-gateway-exec só aceita a palavra direta do Breno. Quando o coordenador
   relata a ordem, o exec não tem como saber se ela é verdadeira. O llm-bench ficou parado o dia todo por isso.
2. **Entrega em turno longo.** O exec ocupado só lê o herdr-message quando o turno acaba.

O herdr-ordem resolve bem o 1 (se a origem for verificável) e só parcialmente o 2 (ver seção 5).

## 2. Comando

```
herdr-ordem [--espera SEG] <agent> "texto literal"
```

Fluxo:

1. Prova de origem (seção 3). Sem prova, recusa.
2. Grava `DECISAO-BRENO-<yyyymmdd-hhmmss>-<agent>-<id8>.txt` com: texto literal, data e hora, agent alvo, fonte
   (`console`), identificador da ordem (uuid), prova de origem coletada. Também acrescenta uma linha em
   `~/.local/state/herdr-ordem/registry.jsonl` (append-only, hash encadeado).
3. `herdr-can-send <agent> --json` e decide pelo código:

| Código | Ação |
|---|---|
| 0 | `herdr agent prompt`, com a marca |
| 0 com agent working (`can-send --allow-working`) | `herdr agent prompt` (entra na fila interna do TUI) |
| 1 (rascunho humano) | não escreve na caixa; fica retida (ver bloco no topo: sem fila nesta fatia) |
| 2 (diálogo ou seletor) | idem: nunca digita num formulário (pode escolher opção); fica retida |
| 3 (blocked, com --allow-working) e 4 (leitura falhou) | retida |
| 5 (virou shell) | recusa e avisa no console |

4. Recibo no console: `submitted` (recibo `agent_prompted` do pane esperado), `retida`, `incerto` ou
   `recusado` (motivo). `submitted` prova que o Herdr aceitou o texto, não que o agent leu (mesma limitação do
   P-H1).

Marca no texto entregue, primeira linha:
`[ORDEM DO BRENO (console) id=<uuid> arquivo=<caminho>; registrada pelo herdr-ordem no console; o registro e gravavel por qualquer processo do usuario; nao e assinatura; confira com: herdr-ordem verify <uuid>]` seguida do texto literal.

## 3. Autenticidade: o que dá e o que não dá para provar

Fato do código atual: `Runtime.caller()` do herdr-message prova o chamador por ancestralidade de processo
(processo atual descende do shell de um pane, com o processo em primeiro plano dele). Isso identifica agent, mas
**ausência de pane não prova humano**:

- Um agent pode sair da árvore com `setsid`, `systemd-run --user`, duplo fork ou `hyprctl dispatch exec`. O processo
  resultante não descende de nenhum pane e pareceria "console".
- Um agent pode digitar no pane de shell do Breno com `herdr pane run`, e o comando rodaria com a ancestralidade
  de um pane sem agent.
- Todos os agents rodam com o mesmo usuário Unix: qualquer segredo em arquivo, variável ou socket do usuário é
  legível por eles.

Portanto **não existe prova criptográfica de que foi o Breno** sem sair do uso de um único usuário. O que dá:

| Camada | O que prova | O que não prova |
|---|---|---|
| Ancestralidade: a cadeia termina num emulador de terminal do usuário (foot, alacritty, kitty) ou num pane do Herdr sem agent, nunca num agent | Quem chamou não é um agent filho direto | Agent com `setsid`/`hyprctl exec` |
| TTY de controle presente e dono do terminal gráfico (`/proc/<pid>/stat` tty_nr, `/dev/pts/N` dono) | Foi um terminal interativo | Agent com pty próprio (`script`, `python pty`) |
| Desafio humano: o comando mostra um código curto no TTY e exige a digitação de volta | Há alguém no teclado do terminal | Agent que controla esse pty |
| Registro append-only com hash encadeado e a prova coletada | Toda ordem fica auditável; forja deixa rastro | Impede a forja |
| Confirmação fora do alcance dos agents (segundo usuário Unix, chave de hardware, confirmação no desktop) | Sim, é o único nível forte | Exige serviço ou usuário novo (sem autorização hoje) |

Recomendação: adotar as quatro primeiras camadas (custo baixo) e declarar o limite no próprio texto da marca:
"registrada pelo herdr-ordem no console; o registro é gravável por qualquer processo do usuário; não é assinatura".

## 4. Risco de forjar autoridade e mitigação

**Risco principal:** o destinatário não consegue distinguir a marca verdadeira de uma digitada por outro agent
com `herdr agent prompt`, porque o texto é idêntico. Isso já é verdade hoje para qualquer texto "do Breno".

Mitigações:

1. **O destinatário verifica, não confia na marca.** A marca traz o `id`; o agent roda
   `herdr-ordem verify <id>`, que confere o registro e devolve texto, hora e prova coletada. Ordem sem registro
   é tratada como relato. Isso depende de regra no CLAUDE.md/AGENTS.md dos execs que aceitam ordem direta.
2. **Ordem não amplia permissão por si.** Ela vale como se o Breno tivesse digitado, e as regras que exigem aval
   explícito continuam podendo exigir texto exato (ex.: "autorizo a janela X").
3. **Comando de ordem destrutiva exige confirmação no console** (`--confirmo`), mesmo com a origem registrada.
4. **Alerta no console quando alguém não-console tenta gravar no registro** (arquivo com `chattr +a` não vale
   com o mesmo usuário; ver nota 3).
5. **Rastro de uso:** cada `herdr-ordem verify` fica no registro, e o vigia pode listar ordens nunca verificadas.

Nota 3: com o mesmo usuário, o registro é adulterável por agent. O hash encadeado detecta edição no meio, não
anexo forjado no fim; por isso o item de fora do alcance (segundo usuário ou hardware) é o único fechamento real.
Decisão do Breno: aceitar o limite ou autorizar o usuário/serviço extra.

## 5. Claude versus Codex, e a promessa de "alcançar turno longo"

Medido (herdr-capabilities, P-H1): `agent prompt` a Claude em turno com um comando longo **entra como "Queued" e
só é processado no fim do turno** (enviado 11:37:43, respondido 11:38:27). Não foi medido turno com várias
chamadas de ferramenta; o Claude Code recente pode injetar mensagem em fila entre chamadas, mas isso não foi
provado aqui. Para Codex: não testado (Enter durante `working` pode enfileirar ou ajustar o turno). Antes de
prometer "alcança exec em turno longo" é preciso uma medição curta nos dois (1 hora de trabalho, sem alterar nada).

Opções reais para turno longo, em ordem de custo:

1. `--interromper`: Esc e depois o texto. Interrompe o trabalho do agent; só com confirmação do Breno no console.
2. Canal por hook (já provado só no Claude, P-H5): o hook imprime a ordem na próxima chamada de ferramenta.
   Hook no Codex segue sem autorização.
3. Aceitar o limite: ordem entra na fila interna e chega no fim do turno, que ainda é melhor que a fila do
   ledger parada por `guard_refused`.

Diferenças de entrega: Claude com rascunho humano ou seletor fica no código 1/2 (retida). Codex ganha sessão só
depois do primeiro turno, então a fila do ledger recusa Codex recém-criado (`identity_unproven: session
missing`); nesse caso só resta o prompt direto.

## 6. O que muda nos componentes

| Componente | Mudança | Dono |
|---|---|---|
| `herdr-can-send` | Nenhuma de semântica. `herdr-ordem` usa o `--json` e `--allow-working`. Opcional: `--json` passa a expor `ordem_entregavel` para evitar duplicar a regra | herdr-mesh-tools-exec |
| `herdr-message` | Novo tipo `ordem` (campos: marca, id, arquivo da decisão), sem prazo de 24 h de descarte silencioso, com recibo ao console; idempotência pela `--key` = id da ordem. Recusa o tipo `ordem` vindo de `Runtime.caller()` que seja agent | herdr-mesh-tools-exec |
| `bin/herdr-ordem` (novo) + `verify` + registro | Tudo da seção 2 a 4 | herdr-mesh-tools-exec |
| Regra de aceite no exec destinatário (verificar o id antes de agir) | Texto em CLAUDE.md/AGENTS.md de cada space que aceita ordem direta | exec de cada space, com o coordenador |
| Origem de entrada nativa no Herdr (o servidor marcar "veio do cliente humano") | Mudança no core do Herdr: única forma de provar origem sem depender de heurística de processo | herdr-exec, e só com decisão do Breno (mesmo tipo de decisão do patch do Codex) |
| Hook de leitura em turno longo | Claude: dentro do escopo; Codex: segue fora, precisa de autorização | herdr-mesh-tools-exec (Claude), Breno (Codex) |

## 7. Fatias propostas (se o Breno aprovar)

1. **F-ordem-1:** `herdr-ordem` com gravação da decisão, `herdr-can-send`, entrega e recibo; retenção para códigos 1, 2, 3 e 4;
   camadas 1 a 4 de prova; testes (incluindo agent tentando se passar por console). Revisão nível 2 (gatilho:
   protocolo entre agents).
2. **F-ordem-2:** `verify` e regra de aceite para os execs que hoje só aceitam a palavra direta do Breno.
3. **Medição:** Claude e Codex em turno longo com várias ferramentas (sem alterar configuração).
4. **Decisão separada:** origem nativa no Herdr (herdr-exec) ou segundo usuário.

## 8. Decisões que são do Breno

1. Aceitar o limite de autenticidade (mesmo usuário Unix) ou autorizar o fechamento forte.
2. `--interromper` permitido, e em que condições.
3. Se a origem nativa no Herdr (core) entra no pedido ao herdr-exec.
4. Hook de leitura no Codex (continua sem autorização).
