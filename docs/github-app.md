# Publicar como CodeMurphy no GitHub

O autor de uma revisão é a identidade do token que a enviou. No [workflow deste repositório](../.github/workflows/codemurphy.yml), o Actions executa o job e o GitHub App publica a decisão como `codemurphy-review[bot]`. O GitHub controla a apresentação do selo de bot. A opção `publisher-login` identifica o autor para evitar duplicatas. Ela não muda a autoria.

## Ativar neste repositório

1. Use o GitHub App [`codemurphy-review`](https://github.com/apps/codemurphy-review) da conta `ramirleite1987-bot` (o nome `codemurphy` é reservado pelo GitHub para a conta @codemurphy). Ele aceita instalação em qualquer conta, para atender também a RLM-IT. Para recriar, [abra o cadastro preenchido](https://github.com/settings/apps/new?name=codemurphy-review&url=https%3A%2F%2Fgithub.com%2Framirleite1987-bot%2Fcodemurphy&public=true&webhook_active=false&contents=read&pull_requests=write). Confira **Contents → Read-only** e **Pull requests → Read and write**. O Actions dispara as revisões, então o webhook pode ficar desativado.
   Depois de criar, abra **General → Display information**, clique em **Upload a logo** e envie [docs/assets/codemurphy-logo.png](assets/codemurphy-logo.png) (512×512). Use `#5B21B6` em **Badge background color**. O nome e o ícone aparecem em cada revisão como **codemurphy** com o selo **bot**, no lugar de `github-actions`. O selo é do GitHub e não pode ser removido.
2. Em **Install App**, instale o App apenas nos repositórios que devem receber revisões. Confira se o endereço do App termina em `/apps/codemurphy-review`. A disponibilidade do nome é determinada pelo GitHub.
3. Em **General → Private keys**, gere a chave privada do App. Guarde o arquivo PEM em local seguro. Copie o **Client ID** da página de configuração do App.
4. Nos [segredos do Actions](https://github.com/ramirleite1987-bot/codemurphy/settings/secrets/actions), salve as entradas abaixo. Nunca envie o PEM por chat, em um PR ou no repositório.
5. Nas [variáveis do Actions](https://github.com/ramirleite1987-bot/codemurphy/settings/variables/actions), cadastre `CODEMURPHY_APP_CLIENT_ID` com o Client ID. O workflow fica inativo enquanto essa variável estiver vazia.

| Segredo | Uso |
| --- | --- |
| `CODEMURPHY_APP_PRIVATE_KEY` | Conteúdo completo do PEM, incluindo cabeçalhos e quebras de linha |
| `OPENAI_API_KEY` | Revisor principal do [perfil local](../examples/self-review.json) |
| `ANTHROPIC_API_KEY` | Segundo revisor para verificar as propostas do principal |
| `POSTHOG_PROJECT_KEY` | Opcional, habilita o envio das [métricas](telemetry.md) |

O workflow precisa estar em `main`. Ao abrir, reabrir, atualizar ou marcar como pronta uma PR interna para essa branch, ele lê a versão da Action no commit de base. Rascunhos e forks ficam de fora. A [Action oficial de autenticação](https://github.com/actions/create-github-app-token) emite um token temporário limitado ao repositório atual. Um identificador de App divergente ou um token ausente interrompe o job antes da publicação.

## Conferir a primeira decisão

Em uma PR interna, confira o autor e o estado na linha do tempo da PR. Para consultar a API sem fazer alterações, substitua `123` pelo número da PR.

```sh
gh api repos/ramirleite1987-bot/codemurphy/pulls/123/reviews \
  --jq '.[] | select(.user.login=="codemurphy-review[bot]") | [.state, .commit_id]'
```

- `APPROVED` indica revisão completa sem achados que atinjam os critérios de bloqueio.
- `CHANGES_REQUESTED` indica achados confirmados ou determinísticos. As indicações de linha pertencem à mesma revisão.
- Se a revisão estiver incompleta, o job informa a causa e suspende o veredito. Não há uma segunda tentativa como comentário avulso.

O efeito da decisão nas regras de merge depende das proteções da branch. O workflow não executa merge. Desative novas execuções removendo a variável `CODEMURPHY_APP_CLIENT_ID` e cancele jobs em andamento caso necessário.

## Ativar no leadman (ou em outro projeto com o workflow de observação)

Projetos que seguem [o exemplo com settings](../examples/github-review-settings.yml) publicam hoje com o token padrão (`github-actions[bot]`) ou ficam só em observação. Para revisar como `codemurphy-review[bot]` com veredito por score:

1. Instale o App no repositório (**Install App → Configure → Only select repositories**).
2. Em **Settings → Secrets and variables → Actions** do repositório, crie o segredo `CODEMURPHY_APP_PRIVATE_KEY` (PEM completo) e a variável `CODEMURPHY_APP_CLIENT_ID` (Client ID do App).
3. No job `review` do workflow, adicione antes da Action os dois passos abaixo e passe o token. Atualize o SHA da Action para a versão com `review.approval`.

```yaml
      - id: app
        uses: actions/create-github-app-token@f418cff399f7aef4c2f0ad47e25ca7a6abbdd6fc # v3.4.0
        with:
          client-id: ${{ vars.CODEMURPHY_APP_CLIENT_ID }}
          private-key: ${{ secrets.CODEMURPHY_APP_PRIVATE_KEY }}
          permission-contents: read
          permission-pull-requests: write
      - name: Verify CodeMurphy identity
        if: steps.app.outputs.app-slug != 'codemurphy-review' || steps.app.outputs.token == ''
        run: |
          echo "::error::Expected an installation token for codemurphy-review[bot]."
          exit 1
      - id: review
        uses: ramirleite1987-bot/codemurphy@COMMIT_SHA
        with:
          github-token: ${{ steps.app.outputs.token }}
          publisher-login: ${{ steps.app.outputs.app-slug }}[bot]
          trusted-base: main
          publish: 'true'              # 'false' mantém a observação, já com o score no resumo
          review-mode: approve-reject
          publish-scope: primary
          incremental: 'false'
          cline-api-key: ${{ secrets.CLINE_API_KEY }}
```

4. No `.codemurphy.json` da branch base, ative a regra de aprovação. Com um único modelo (sem `verify_with`), use `require_verifier: false`:

```json
"review": {
  "approval": {"min_score": 80, "require_verifier": false}
}
```

Para observar antes de publicar, mantenha `publish: 'false'`: o resumo da execução mostra o score, os comentários pendentes e se o CodeMurphy aprovaria. Veja [aprovação por score](review-modes.md#aprovação-por-score-reviewapproval).

Comentários de outros workflows (por exemplo, um relatório de evals publicado com `${{ github.token }}`) continuam como `github-actions[bot]`. Para que também apareçam como CodeMurphy, use o mesmo token do App nesses passos.

## Usar em outro projeto

Instale o App nesse repositório e configure os segredos e a variável do Actions nele. A chave privada dá acesso às instalações do App. Só a disponibilize em repositórios com administração confiável.

Copie [o workflow de exemplo](../examples/github-review.yml) e coloque a configuração do projeto em `.codemurphy.json` na branch base. O exemplo externo fixa o commit publicado `68a9ec6`, que já suporta o modo formal e o token do App. Para obter os novos recursos, atualize o SHA após publicar esta versão. Se partir de [examples/codemurphy.json](../examples/codemurphy.json), defina `review.verify_with` como `"claude"`, habilite `review.structured_comments` e adapte as regras. Sem `review.approval`, qualquer arquivo excluído impede um veredito formal; com ele, os excluídos pela política do projeto não impedem. Se o App tiver outro identificador, ajuste a verificação de identidade no workflow. O login mostrado pelo GitHub acompanhará esse identificador.
