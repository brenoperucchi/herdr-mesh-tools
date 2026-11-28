# Melhorias adiadas · herdr-ordem (F-ordem-1)

Cada item tem gatilho (o que faz voltar a ele) e validade (quando reavaliar se o gatilho não apareceu).

- **Fila com remetente "console" no `herdr-message`.** Hoje a ordem retida (`held`) depende de `reentregar` ou de
  `--espera`, porque o ledger só aceita remetente provado como agent e o console não é agent. Melhoria: um remetente
  "console" no `herdr-message`, com a prova de origem do `herdr-ordem`, para a ordem ficar na fila durável e chegar
  quando a caixa liberar. Gatilho: ordem retida que ninguém reentregou, ou o Breno pedir entrega sem ficar no console.
  Validade: reavaliar após 2 semanas de uso do `herdr-ordem`. Decisão do coordenador de 28/11/2026 (00:25): fatia
  própria, fora da F-ordem-1.
- **Suporte a `tmux`.** Dentro do tmux a ancestralidade não chega ao terminal gráfico e a ordem é recusada. Aceitar
  `tmux: server` acima reabriria o duplo fork. Melhoria: uma prova que atravesse o tmux sem aceitar o servidor.
  Gatilho: o Breno precisar dar ordens de dentro do tmux com frequência. Validade: 2 semanas.
- **Medição de Claude e Codex em turno longo.** Sem `--interromper`, a ordem entra na fila interna do TUI. Só medi
  Claude com um comando longo único; Codex não foi testado. Gatilho: exec ocupado por mais de 5 minutos sem ler a
  ordem. Validade: 1 semana.
- **`--interromper`** e **`--confirmo` para ordem destrutiva.** O Breno decidiu "depois". Sem gatilho próprio.
- **Alerta de gravação no registro fora do console e lista do vigia de ordens nunca verificadas.** Previstos na
  proposta, fora da F-ordem-1. Gatilho: ordem emitida e nunca verificada pelo destinatário. Validade: 2 semanas.
- **Limpeza das travas `order-<id8>.lock`** (arquivos de 0 byte, uma por ordem). Sem efeito funcional. Gatilho:
  mais de 500 arquivos no diretório de estado. Validade: 1 mês.
- **Ordem para Codex antes do primeiro turno.** Hoje o alvo sem sessão provada é recusado. Melhoria: aguardar a
  sessão. Gatilho: pedido do Breno de ordem a um Codex recém-criado. Validade: 2 semanas.
