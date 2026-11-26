# Despertador único dos spaces

`bin/herdr-spaces-wake` executa um ciclo determinístico. `tick` usa dry-run por padrão. `status` e `hook` leem o resumo sem executar o ciclo. O estado fica em diretório privado 0700 e os arquivos em 0600. O journal recebe o resumo JSON por ciclo.

## Parâmetros propostos

A política de exemplo está em `config/herdr-spaces-wake.policy.json`. Os valores propostos são ciclo de 300 segundos, inatividade superior a 600 segundos, três intervalos estáveis para inferência do Codex unknown, revisão pronta por 300 segundos de parada, uma segunda tentativa após 600 segundos e escalada após mais 600 segundos. O freio diário é de seis envios confirmados por space. A janela noturna é 23h–07h em America/Sao_Paulo. Revisão e inatividade têm incidentes separados. O modo emit está desligado por padrão.

`pilot_space` está limitado a lastro-rust. Para a futura ativação autorizada, a política deve conter `emit_enabled=true` e `pilot_start` em epoch segundos, com validade de até 172800 segundos. O CLI exige também `--emit`. Estado de dry-run e de envio real usam diretórios distintos; a mudança de modo no mesmo diretório é recusada. A configuração aplicada e seu período devem ser registrados pelo operador antes da ativação.

## Fontes e interpretação

O cadastro `coordenacao.json` define os nomes e os caminhos das declarações. Cada fonte deve ser JSON regular e limitado, com identidade de exec única observada pelo Herdr. O ciclo guarda hashes da tela e campos curtos de estado, sem copiar o texto da tela para o resumo. Working, human, pausa declarada, guardian em espera, rascunho, diálogo e identidade não comprovada impedem toque.

Uma revisão deve estar relacionada ao estado atual por `review_round` igual ao nome/caminho da rodada, ou ter métricas mais novas que o updated_at da declaração. O campo explícito é preferível quando o produtor atualiza sua declaração depois de uma revisão terminar. A última rodada numerada é verificada por manifesto, hashes dos vereditos e cobertura. Rodadas anteriores não são reprocessadas. Uma revisão parcial é apresentada como parcial. Sem vínculo ou prova de integridade, o ciclo mostra a lacuna em vez de sugerir aprovação.

A exclusividade consulta os timers antigos via systemctl e observa as ferramentas nativas CronCreate/CronDelete/CronList e ScheduleWakeup, usadas pelos dois modos de /loop no Claude. A leitura usa somente os IDs/resultados dessas ferramentas nos arquivos nativos das sessões relevantes. O formato é interno e pode mudar; resultado incompleto, fonte ausente e formato desconhecido impedem emissão. Jobs ativos são tratados conservadoramente como concorrentes. O resumo registra quantas fontes foram conferidas e o motivo da recusa.

`native_sessions` recebe os caminhos absolutos dos arquivos nativos relevantes, definidos junto ao coordenador na instalação. Isso permite observar o estado do cron mesmo com sua UI fechada. A sessão Claude do destinatário é conferida adicionalmente antes de qualquer tentativa, sem fazer a sessão de outro space bloquear toda a fila. Fontes configuradas explicitamente em native_sessions são globais. A checagem cobre o coordenador e o alvo, além das fontes globais configuradas; processos externos que enviem diretamente ao PTY permanecem fora do protocolo cooperativo. Se a sessão do coordenador estiver fechada e não houver fonte configurada para ela, a cobertura de exclusividade aparece como ausente. Esse vínculo precisa ser preenchido no pacote instalado. A observação de logs internos não substitui uma API autoritativa do agendador e é uma limitação explícita desta v1 cooperativa.

O `Runtime` existente faz reserva física, guarda e submissão canônica por `herdr agent prompt`. O serviço se identifica como aviso automático. A primeira intenção é persistida antes da chamada. Efeito incerto fica unknown, com item no painel, sem nova tentativa automática. Dois envios aceitos sem reação levam à escalada. Mudança de working/declaração pode registrar reação sem afirmar conclusão de trabalho. A corrida residual entre a última checagem e o PTY permanece a do envio canônico atual.

## Pacote de instalação a submeter ao Breno

1. Copiar a política de exemplo para o diretório de observação escolhido, com as fontes nativas conferidas e os parâmetros fixados pelo Breno. Conferir a parada dos mecanismos antigos pelos respectivos donos.
2. Aplicar, com o dono do painel, `proposals/despertador-unico/painel.patch` sobre o arquivo-base conferido. Copiar `painel-adapter.py` como `wake_panel_adapter.py` junto ao painel. Acrescentar ao cadastro a chave `despertador_unico` com o caminho absoluto do diretório de estado de observação. O adaptador recalcula saúde a cada refresh, inclusive sem coordenador aberto. Sem ciclo válido há mais de 900 segundos, fonte inválida ou reboot, ele publica um item de saúde para exibição. Isso também detecta um timer parado, que OnFailure sozinho não detecta.
3. Submeter `proposals/despertador-unico/hook.json` ao coordenador para mesclar às configurações dele, preservando hooks existentes. O hook é leitor adicional e não executa tick. Submeter `proposals/despertador-unico/vigia` como proposta de leitor para cerebro/scripts/vigia. A proposta substitui o leitor do relógio anterior e deve ser conferida pelo dono antes da aplicação.
4. Após aval de instalação, copiar os três exemplos de `systemd/` para as units user correspondentes e executar daemon-reload, enable e start do timer. Os exemplos rodam somente tick em dry-run e não contêm --emit. A instalação inclui verificação de Linger e do próximo disparo no ambiente do Breno, sem alterar essa configuração automaticamente.
5. Observar um dia, conferir journal/status e parar o timer ao terminar a janela de avaliação aprovada. O relatório deve distinguir simulação, oportunidades reais e cobertura ausente. Um dia sem candidato real não comprova um despertar. O estado de observação é preservado para auditoria.
6. Solicitar novo aval para preparar a política e a unit de envio real do piloto Lastro por 48 horas. A troca de arquivo de estado, flag e política é explícita. Após o piloto, entregar o resultado antes de ampliar para outros spaces.

Os exemplos e propostas são arquivos do repositório. Nenhuma instalação global é feita pelo CLI. O cadastro e as fontes de estado são lidos; `decisoes.json` é lido para evitar duplicar uma pergunta já associada ao space e nunca é sobrescrito. Novas escaladas ficam em `escalations.json`. Em dry-run, são propostas identificadas como simulação e não entram nas perguntas reais; falha de saúde continua visível.

## Operação e desligamento

Depois da instalação aprovada, `herdr-spaces-wake status` informa o último ciclo, idade, motivos e escaladas. O leitor de status recalcula saúde sem alterar arquivos. A agenda real deve ser consultada em `systemctl --user list-timers --all herdr-spaces-wake.timer`.

O desligamento proposto é `systemctl --user stop herdr-spaces-wake.timer`, seguido da conferência de ausência de execução do serviço. Uma execução manual de tick usa o mesmo lock do timer. Preservar o diretório de estado e efeitos incertos. A retirada do adaptador/hook é feita pelos donos com os backups conferidos durante a instalação. Arquivos de outros serviços e timers permanecem sob suas autorizações próprias.

## Evidência local

Os testes em `tests/test_spaces_wake.py` usam filesystem temporário, HOME fictício, relógios controlados e runtime falso. Os replays de Lastro 174/176/177 são fixtures sintéticas identificadas, com dois pareceres e manifesto, e verificam o caminho de detecção e a mensagem concreta. Eles não são prova de envio real nem de consumo por um agente. O envio real permanece condicionado ao piloto autorizado e às observações de identidade e composição no instante do efeito.

## Ajustes após a revisão inicial

A medição usa o último instante observado para detectar lacunas e a duração monotônica acumulada para contar intervalos completos. Jitter não cria intervalos adicionais. Novas paradas após reação têm episódios próprios, sob o mesmo freio diário. Uma revisão já consumida por reação deixa de ocultar a inatividade genérica. Esperas humanas têm chave própria e podem reaparecer quando houver nova espera.

A correspondência de decisão é explícita: o estado pode declarar `decision_id`, comparado com o `id` e `space_id` do item no painel. Sem esse vínculo não se presume que outra decisão do mesmo space cubra a espera. Quando o item correspondente aparece, a escalada própria redundante é retirada. Isso pode revelar uma pergunta aparentemente duplicada nos produtores legados; o dono deve acrescentar o vínculo, sem o coletor adivinhar assuntos.

A última guarda reconsulta o inventário do Herdr e recusa mudança/ausência/ambiguidade da encarnação do coordenador. Também revalida os artefatos de revisão antes do efeito. A exclusividade confere o timer antigo e seu serviço homônimo (`nome.timer` → `nome.service`); o operador deve validar esse vínculo na instalação. Timer masked só é livre com estado inativo; serviço ainda executando impede envio.

CronCreate aceita os resultados nativos `recurring job` e `one-shot task`. ScheduleWakeup, usado no loop dinâmico, é concorrente até um stop explícito confirmado. Não se presume expiração por relógio ou execução de one-shot: ausência de remoção/listagem comprovada impede envio. Isso é conservador e pode exigir encerrar/listar o agendamento pelo dono. A leitura não executa esses comandos. Linha de formato inválido recusa com diagnóstico.

Os intervalos de repetição usam boot e monotonic; reboot ou recuo civil reinicia a medição conservadora, preservando recibos. A correção do relógio não prende o serviço ao horário anterior. Dry-run não toma a reserva física dos destinatários: observa as guardas e registra proposta sem bloquear entregas reais. Por isso a reserva real só é exercitada em testes de processo e no piloto autorizado.

Um efeito unknown vira pendência no próprio ciclo, ou na recuperação da intenção após crash, mesmo com fonte atual ausente. A disposição manual posterior usa `herdr-spaces-wake --state-dir <diretório absoluto> reconcile --incident <id> --resolution observed|not_observed --evidence <JSON absoluto>`. O operador deve primeiro reunir prova e autorização do dono; a ferramenta registra uma declaração do operador e seu documento, não autentica autoridade humana nem fabrica recibo de transporte. O resultado histórico unknown permanece intacto. Reconciliação não autoriza replay e fecha o episódio; repetição idêntica não duplica o registro. Novos episódios precisam de nova evidência normal. Incident ID e tentativas estão no arquivo privado state.json. Incidentes resolvidos com mais de sete dias e cotas de dias anteriores são removidos; pendências incertas sem disposição são preservadas.

O contador de episódios é separado da evidência temporal: erros e pausas não fazem o contador voltar a zero. Apenas working observado ou entrada/saída de espera humana delimitam reação; mudança de tela isolada não abre episódio, pois pode ser eco do próprio toque ou erro de API. Ela reinicia a estabilidade para nova candidatura, mas conserva o teto do incidente. Revisões consumidas têm tombstone separado da retenção dos recibos. Na instalação, conferir por leitura a agenda do coordenador e do alvo; se ScheduleWakeup estiver ativo, o dono deve usar a ferramenta nativa ScheduleWakeup com stop=true e confirmar o resultado. O coletor nunca executa essa alteração.

A admissão específica do despertador para Codex unknown usa a candidatura temporal já medida, compara novamente a tela com a evidência estável, exige o padrão ocioso existente e can-send 0, e compara identidade/sequência/tela outra vez. A ausência isolada de interactive_ready é tolerada; False explícito recusa. Nenhum campo é inventado e a regra compartilhada do herdr-message não foi alterada.

A retenção nunca remove tentativas unknown, mesmo depois da disposição manual, nem os seus documentos de reconciliação. IDs de revisões consumidas são conservados separadamente dos detalhes dos recibos. Incerteza aberta no mesmo binding/passo bloqueia novos episódios, inclusive depois de uma mudança de tela ou reação. A resolução do operador não é recibo de transporte, não libera replay e permanece auditável.

O fechamento de review passa por uma única operação de consumo: reação working, mudança de passo e disposição manual gravam o mesmo tombstone. Entrada em espera humana encerra escaladas anteriores confirmadas, sem encerrar efeito incerto. Episódios não observados há sete dias só são podados se não sustentarem incidente aberto ou incerto. Tombstone de revisão obsoleta só é retirado quando uma fonte válida do mesmo vínculo comprova outra rodada vinculada e o recibo antigo já saiu da retenção; ausência/erro de fonte não prova obsolescência.

No caminho específico unknown, o despertador valida diretamente o recibo de can-send: processo e codigo 0, pode_enviar=true e pane idêntico continuam obrigatórios. O rótulo unknown só é tolerado junto da evidência temporal e da tela ociosa revalidada. Códigos 1–4 nunca são contornados. O teste de ciclo conserva essa implementação, substituindo somente subprocessos/leituras por I/O falso.

Se uma candidatura coletada como idle/done virar unknown na admissão, ela é recusada; a classificação atual será medida pelo próximo ciclo. A troca de classe entre unknown e parada conhecida reinicia a evidência temporal. Assim, uma revisão pronta pelo limiar de um ciclo não usa a exceção unknown sem três intervalos completos de observação nessa classe.
