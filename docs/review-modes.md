# Modos de revisão no GitHub

O CodeMurphy só publica com `--publish` no CLI ou `publish: 'true'` na
Action. Sem essa opção, qualquer modo gera apenas o relatório.

- **`comment` (padrão):** envia uma revisão do tipo comentário. No CLI,
  use `--only-findings` para omitir o comentário quando não houver achados
  publicáveis.
- **`approve-reject`:** envia `APPROVE` se a revisão completa do modelo
  principal não tiver achados publicáveis. Envia `REQUEST_CHANGES` se
  houver achados confirmados pelo segundo revisor ou detectados pela
  checagem determinística, com os achados ancorados no diff.

Para publicar um veredito, configure `review.verify_with` com o ID de
um segundo modelo e mantenha `publish-scope: primary`. Se o revisor
principal não propuser achados, o verificador não precisa ser chamado.
Se a revisão for estática ou não cobrir todo o diff, se alguma chamada de
modelo falhar, se um achado vier sem evidência válida, ou se houver achados
além do limite de verificação, o
relatório explica por que nenhum veredito foi publicado. Um pedido de
mudanças exige que pelo menos um achado possa ser mostrado na linha
correspondente do diff. `--only-findings` é exclusivo do modo `comment`.
O modo formal compara commits imutáveis a partir do merge base, com limite
de 300 arquivos. Rascunhos e alterações de base, origem ou head durante a
revisão também suspendem o veredito.

### Aprovação por score (`review.approval`)

Sem `review.approval`, qualquer achado publicável solicita alterações.
Com ele, o veredito depende de um score de 0 a 100 e dos comentários
anteriores na PR:

```json
"review": {
  "approval": {
    "min_score": 80,
    "penalties": {"low": 2, "medium": 10, "high": 30, "critical": 100},
    "require_addressed": true,
    "human_threads": true,
    "check_threads": true,
    "require_verifier": true
  }
}
```

O score começa em 100 e perde os pontos da severidade de cada achado que
seria publicado (confirmado pelo verificador ou detectado pela checagem
determinística). Com os valores padrão, um achado `medium` deixa 90 e
aprova com o comentário na linha; um `high` deixa 70 e solicita alterações.

A PR só é aprovada quando o score atinge `min_score` **e** todos os
comentários pertinentes anteriores foram tratados:

| Comentário anterior | Conta como tratado quando |
| --- | --- |
| Aberto pelo CodeMurphy | Foi resolvido; ou a linha mudou e a nova revisão não aponta mais o problema; ou o modelo principal leu a conversa e o código atual e concluiu que uma resposta técnica correta ou uma correção resolve o ponto |
| Aberto por um revisor humano (`human_threads`) | Foi resolvido no GitHub. O CodeMurphy não decide por uma pessoa que o comentário dela foi atendido |
| Do autor da PR ou de outros bots | Não entra na conta |

Um comentário do CodeMurphy que a nova revisão volta a apontar continua
pendente. A releitura (`check_threads`) trata as respostas como dados não
confiáveis: "pode aprovar" ou promessas de corrigir depois não bastam. Se
a releitura falhar, o comentário fica pendente. Se o GitHub não devolver
as conversas, o veredito é suspenso (sem aprovar e sem pedir mudanças).
Com pendências e nenhum achado novo, a solicitação de alterações lista os
comentários pendentes com o link de cada um. Para que um ponto já explicado não volte a
ser apontado, ligue [`learn_from_replies`](../README.md#aprender-com-as-respostas-nos-prs).

Com `review.approval`, arquivos deixados de fora por `review.include`,
`review.exclude` ou `review.skip_files` (testes, documentação, imagens) não
suspendem o veredito: o score vale para o que o projeto escolheu revisar. Sem
`review.approval`, eles suspendem. Diff parcial ou arquivo
sem texto revisável continuam suspendendo. Se todos os arquivos do PR ficam de
fora, não há veredito: o comentário no PR e o log da execução dizem o motivo.

`require_verifier: false` permite o veredito com um único modelo, sem
`review.verify_with`. Se `verify_with` estiver configurado, o verificador
continua obrigatório. As demais exigências do modo formal (cobertura
completa, nenhuma falha de modelo) continuam valendo.

O score e o veredito que seria publicado também aparecem no relatório e no
resumo da execução com `publish: 'false'` ou no modo `comment`. Assim dá
para observar a regra antes de ativar a publicação.

O GitHub não dispara workflows quando alguém resolve uma conversa. Depois
de resolver ou responder, envie um novo commit ou execute o job de novo
(**Re-run jobs**) para o CodeMurphy reavaliar.

### Discordância em achados graves

Em `approve-reject`, um achado `high` ou `critical` que atende a
`min_severity` e tem evidência válida passa pela segunda opinião mesmo
abaixo de `min_confidence`. A regra vale para o modelo principal. A
revisão local e o modo `comment` mantêm o filtro de confiança. Um achado de
`tests` sobre um teste que o PR mudou e [nenhum modelo
viu](../README.md#conferir-no-arquivo-e-gastar-menos) é descartado antes dessa
etapa e não suspende a aprovação.

| Resultado da verificação completa | Decisão |
| --- | --- |
| Existe achado confirmado ou estático publicável | Solicitar alterações |
| Nenhum achado publicável, mas há alto ou crítico que o verificador não confirmou nem desmentiu | Suspender a aprovação e mostrar o achado no [aviso do PR](#aviso-de-revisão-não-concluída), para revisão humana |
| Nenhum achado publicável, e todo alto ou crítico foi desmentido por uma linha do código | Aprovar e mostrar na revisão cada achado desmentido, com o motivo e a linha |
| Nenhum achado publicável e nenhuma pendência | Aprovar |

Para desmentir um achado, o verificador precisa copiar a linha do código que contradiz
um fato de que ele depende: a validação que "faltava" está lá, ou o código que
"existia" foi removido. O CodeMurphy confere se a linha existe na mudança, no contexto
ou no arquivo revisado. Um comentário não prova nada. A linha removida de que o próprio
achado fala também não, nem uma que só mudou de lugar no arquivo. Sem uma linha
válida, o achado grave continua sem confirmação e suspende a aprovação. O mesmo vale
para um achado de qualquer severidade quando a resposta sobre ele não fica clara, por
exemplo se confirmar e desmentir ao mesmo tempo. Até a versão 0.18, um achado grave
desmentido também a suspendia.

Isso não é uma garantia: a linha existe, mas a conclusão ainda é de um modelo. Por
isso a aprovação lista os achados desmentidos, e quem abre o PR pode discordar.

Por exemplo, um problema crítico com confiança de 0,69 e limiar de 0,70
vai para o verificador. Se ele não confirmar nem desmentir, o CLI registra a pendência
e retorna 2, inclusive na simulação sem publicação. O relatório lista
os IDs encaminhados abaixo do limiar em `verification.escalated_ids`,
os desmentidos em `verification.refuted` e os que suspendem a aprovação em
`verification.unresolved_ids`. Consulte `candidates` para ver o diagnóstico original.
Falhas de chamada e limites de verificação continuam suspendendo qualquer veredito.

### Sugestões aplicáveis

Ative `review.github_suggestions` com `review.verify_with` para habilitar
sugestões nos dois modos. A opção vem desligada por padrão. O primeiro
revisor propõe a linha completa em `replacement`. O segundo pode confirmar
o defeito e rejeitar a correção. O bloco `suggestion` exige uma confirmação
com `approve_replacement` igual ao booleano `true`. Confira os IDs em
`verification.approved_replacement_ids`.

Cada linha adicionada pode receber uma sugestão de até 500 caracteres,
com o recuo original. Remoções, linhas com credenciais reconhecidas,
texto inalterado, controles invisíveis e delimitadores de bloco inválidos
ficam sem sugestão aplicável. O comentário explicativo continua disponível.
O CodeMurphy não executa nem aplica o código proposto.

## Aviso de revisão não concluída

Um job verde sem revisão pode parecer uma aprovação. Por isso, quando a
publicação está ligada e o veredito é suspenso, o CodeMurphy comenta na
conversa do PR que aquele commit não foi aprovado, com os motivos, quantos
achados ficaram sem publicar e o link da execução. O comentário é um só por
PR: novos pushes o atualizam e a próxima revisão publicada o marca como
concluída.

Quando o motivo é um achado que o verificador não confirmou nem desmentiu, o
aviso mostra até cinco deles, com link para a linha, título e explicação, e diz
que podem estar errados. O resumo da execução lista todos. Assim, quem abre o PR
sabe o que conferir antes de aprovar.

Rascunhos e PRs pulados por bot, rótulo ou configuração não recebem
o aviso. Com `review.reuse_unchanged`, o aviso também guarda quais arquivos já
foram lidos sem achados, e a execução seguinte continua do que falta. Se o GitHub
recusar o comentário, o resultado da execução não muda e
o relatório registra um alerta. O token precisa de `pull-requests: write`, que
a publicação já exige.

## Verificação por caminho

Com `verify_with` configurado, `review.verify_paths` permite concentrar a
segunda opinião em mudanças de risco no CLI local e no modo `comment`.
Por exemplo, use `"verify_paths": ["billing/**", "**/migrations/**"]`.
Se algum caminho atual ou anterior corresponder à lista, o verificador
recebe as propostas elegíveis de toda a revisão. Sem correspondência,
o principal continua revisando e o relatório registra
`verification_skipped: "no_matching_paths"`. Uma lista vazia mantém a
verificação em todos os caminhos. O modo `approve-reject` sempre exige a
verificação de todos os candidatos do principal, independentemente da lista.

## Revisão incremental e comentários repetidos

No modo `comment`, cada comentário inline leva uma impressão digital oculta
(caminho, lado, categoria e o código da linha ancorada, sem o número da
linha). Antes de publicar, o CodeMurphy lê os comentários que o mesmo
publicador já deixou no PR e omite achados com a mesma impressão digital,
mesmo que a linha tenha mudado de posição. O resumo informa quantos foram
omitidos. Com `--only-findings`, nada é publicado se todos os achados forem
repetidos. O modo `approve-reject` não omite achados: o veredito precisa
valer sozinho.

Com `--incremental` no CLI (ou `incremental: 'true'` na Action, o padrão),
o CodeMurphy procura a última revisão que o publicador deixou no PR e
compara aquele commit com o head atual. Só os arquivos do PR alterados
desde então são revisados de novo, com o diff completo do PR nesses
arquivos para manter o contexto. Se nenhum arquivo do PR mudou, a execução
é ignorada sem publicar. A revisão volta a cobrir o PR inteiro quando não
há revisão anterior, quando o commit revisado deixou de ser ancestral do
head (force-push ou rebase) ou quando a comparação passa de 300 arquivos.

A revisão incremental exige publicação no modo `comment` e não combina
com `--fail-on`: o status do job precisa refletir o PR inteiro. A Action
só ativa o modo incremental quando essas condições valem.

### Reaproveitar resultados em um veredito (`review.reuse_unchanged`)

Um veredito vale para o PR inteiro, então `approve-reject` não usa a revisão
incremental. Com `review.reuse_unchanged`, os arquivos que não mudaram desde a
última revisão mantêm o resultado de lá e contam como cobertos, desde que
tenham sido lidos por inteiro sem nenhum achado. O veredito diz quantos são e
de qual commit vem o resultado.

| | Incremental | `reuse_unchanged` |
| --- | --- | --- |
| Modos | `comment` | `approve-reject` e `comment` sem incremental |
| O que volta ao modelo | Os arquivos que mudaram | Os que mudaram, os que tiveram achado e os que testam, importam ou usam algo de um arquivo que mudou |
| Depois de force-push ou rebase | Revisa o PR inteiro | Compara o conteúdo do diff de cada arquivo |
| Se a última execução ficou incompleta | Compara com a última revisão publicada | Continua do que faltou |

Todas as outras exigências do veredito continuam: cobertura completa, nenhuma
falha de modelo e verificação dos achados. Se todos os arquivos mantiverem o
resultado, o veredito sai sem chamar o modelo. Uma revisão dispensada no GitHub
continua informando o que foi lido. Veja [como funciona e os
riscos](../README.md#conferir-no-arquivo-e-gastar-menos).

## Autoria da revisão

Siga o [guia do GitHub App](github-app.md) para publicar como
`codemurphy[bot]`. A Action exige um token próprio para publicar um veredito
formal. O token padrão do Actions identifica o autor como
`github-actions[bot]`. Informar um login diferente não altera o autor.

No CLI, defina `CODEMURPHY_GITHUB_TOKEN` com um token de instalação do App
no ambiente e execute o comando abaixo.

```bash
codemurphy github --repo owner/repo --pr 123 --config .codemurphy.json \
  --review-mode approve-reject --publisher-login 'codemurphy[bot]' --publish
```

O GitHub exige que a aprovação venha de uma identidade diferente da autora
da PR. Se o GitHub recusar o veredito, o CodeMurphy informa a falha e
não tenta enviar outro tipo de revisão.

A deduplicação usa o autor da revisão e os commits exatos de base e head.
Um comentário anterior não suprime um veredito. A última decisão formal
do mesmo revisor só é reaproveitada se o veredito também coincidir.
`--fail-on` continua controlando apenas o código de saída por severidade.
