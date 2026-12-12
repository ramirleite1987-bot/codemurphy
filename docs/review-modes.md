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

### Discordância em achados graves

Em `approve-reject`, um achado `high` ou `critical` que atende a
`min_severity` e tem evidência válida passa pela segunda opinião mesmo
abaixo de `min_confidence`. A regra vale para o modelo principal. A
revisão local e o modo `comment` mantêm o filtro de confiança.

| Resultado da verificação completa | Decisão |
| --- | --- |
| Existe achado confirmado ou estático publicável | Solicitar alterações |
| Nenhum achado publicável, mas há alto ou crítico sem confirmação | Suspender a aprovação e indicar a linha para revisão humana |
| Nenhum achado publicável e nenhuma divergência grave | Aprovar |

Por exemplo, um problema crítico com confiança de 0,69 e limiar de 0,70
vai para o verificador. Se ele não confirmar, o CLI registra a pendência
e retorna 2, inclusive na simulação sem publicação. O relatório lista
os IDs encaminhados abaixo do limiar em `verification.escalated_ids`
e os graves sem confirmação em `verification.unresolved_ids`. Consulte
`candidates` para ver o diagnóstico original. Falhas de chamada e limites
de verificação continuam suspendendo qualquer veredito.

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
