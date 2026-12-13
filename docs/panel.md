# Painel do CodeMurphy

`codemurphy panel --config panel.json` serve um painel privado com três abas:

- **Métricas**: revisões, duração p50/p90/p95, custo, tokens, cobertura,
  achados, confirmações, taxa de incompletas e publicações recentes. Os
  números vêm do PostHog (telemetria opt-in, veja [telemetria](telemetry.md)).
- **Modelos**: edita o `.codemurphy.json` de cada repositório permitido,
  incluindo a seção **Execução** (`workflow`): revisão com modelo ligada ou
  desligada e onde os jobs rodam (GitHub, VPS ou a vaga da VPS dedicada à
  revisão). Ela também mostra se o secret de cada chave usada pelos modelos
  existe no repositório. O painel lê só os metadados do secret, nunca o valor;
  as chaves continuam nos secrets do GitHub. A seção **Publicação e
  identidade** liga a publicação na PR (`workflow.publish`; desligada é
  observação) e escolhe comentários ou veredito (`workflow.review_mode`), e
  mostra se o GitHub App que publica como `codemurphy[bot]` está configurado
  no repositório (segredo `CODEMURPHY_APP_PRIVATE_KEY` e variável
  `CODEMURPHY_APP_CLIENT_ID`, só metadados). A seção **Aprovação por score**
  edita `review.approval`: score mínimo, pontos por severidade e as regras
  sobre comentários anteriores e o verificador (veja
  [aprovação por score](review-modes.md#aprovação-por-score-reviewapproval)).
  Os demais campos:
  (modelos, provedor, raciocínio, tokens, preços, modelo principal,
  verificador, severidade, confiança, comentários e idioma, ou o JSON
  completo). Ao salvar, o painel valida com as mesmas regras da Action e abre
  um PR. A mudança vale depois do merge, porque a Action só confia na
  configuração da branch de base.

- **Instalar**: assistente que instala o CodeMurphy em qualquer repositório em
  que o token do painel pode escrever, com um único PR. Veja
  [instalar pelo painel](#instalar-pelo-painel).

O painel escuta só em loopback e foi feito para ficar atrás de uma rede
privada (no vps-infra: `tailscale serve`, só na tailnet). Ele recusa nomes de
host fora de `allowed_hosts` (DNS rebinding), exige um cabeçalho próprio em
todo POST (CSRF) e não aceita repositórios fora da lista.

## Como interpretar as métricas

Escolha o repositório e o período para acompanhar o mesmo projeto ao longo do tempo.

- **Duração p95** indica o tempo em que cerca de 95% das revisões terminaram.
  No resumo, o relógio cobre a execução do comando. Na tabela por modelo,
  mede o intervalo entre o início da primeira chamada e o fim da última.
- **Linhas preparadas** divide o total de linhas alteradas preparadas pelo
  total de linhas elegíveis. Uma falha no provedor pode deixar a revisão
  incompleta mesmo quando todas as linhas foram preparadas.
- **Confirmados / verificados** conta quantos achados o segundo modelo
  confirmou entre os candidatos avaliados em execuções sem falhas de chamada.
  O traço indica ausência de verificações válidas. Use o feedback humano
  e [casos rotulados](benchmark.md) para medir a utilidade e a precisão.
- **Publicação** mostra o veredito quando a telemetria registrou uma aprovação
  ou um pedido de alterações. As demais linhas mostram o estado da publicação.

## Configuração

```json
{
  "listen": "127.0.0.1",
  "port": 8787,
  "allowed_hosts": ["vps01", "vps01.tailnet-xxxx.ts.net"],
  "repos": ["RLM-IT/leadman"],
  "config_path": ".codemurphy.json",
  "config_paths": {"acme/app": ".codemurphy.openrouter.json"},
  "posthog": {"host": "https://us.posthog.com", "project_id": 12345},
  "dashboard_url": "https://us.posthog.com/project/12345/dashboard/678",
  "install": {
    "owners": ["RLM-IT", "ramirleite1987-bot"],
    "app": {"slug": "codemurphy", "client_id": "Iv23li..."}
  }
}
```

`config_paths` é opcional: indica, por repositório, o arquivo que a revisão
com modelo lê quando ele não é o `config_path` padrão. É o caso de quem mantém
os modelos num arquivo separado (por exemplo `.codemurphy.openrouter.json`) para
a checagem de credenciais continuar com o escopo do `.codemurphy.json`.

Credenciais (nunca chegam à página), lidas de credenciais do systemd
(`LoadCredential`) ou do ambiente:

| Credencial systemd | Variável | Para quê |
| --- | --- | --- |
| `github-token` | `CODEMURPHY_PANEL_GITHUB_TOKEN` | Token fine-grained com *Contents* e *Pull requests* de leitura e escrita nos repositórios da lista. Opcional: *Secrets* só de leitura, para mostrar se as chaves estão cadastradas |
| `posthog-key` | `POSTHOG_PERSONAL_API_KEY` | Personal API key do PostHog com `query:read` |
| `app-private-key` | `CODEMURPHY_APP_PRIVATE_KEY` | Opcional: PEM do GitHub App, que o assistente grava como segredo em cada repositório instalado |
| `posthog-project-key` | `CODEMURPHY_POSTHOG_KEY` | Opcional: project API key (`phc_…`) que o assistente grava como `POSTHOG_PROJECT_KEY` |

Sem o token do GitHub, a aba Modelos fica indisponível; sem o PostHog, a aba
Métricas avisa que não está configurada.

## Execução sem variáveis do repositório

Para a seção Execução ter efeito, o workflow do repositório precisa ler
`workflow.runner`, `workflow.review`, `workflow.publish` e
`workflow.review_mode` da configuração, e não de `vars.*`. O
[exemplo](../examples/github-review-settings.yml) mostra o formato: um job
`settings` decide o runner, se a revisão com modelo roda, se publica e o tipo
de revisão; os jobs seguintes usam `fromJSON(needs.settings.outputs.runs-on)`,
`needs.settings.outputs.publish` e `needs.settings.outputs.review-mode`. Com o
GitHub App configurado, o exemplo publica como `codemurphy[bot]`; sem ele,
publica comentários como `github-actions[bot]`, e o veredito formal falha
com um aviso pedindo o App. O token do painel precisa de **Secrets: read** e
**Variables: read** para mostrar o status das chaves e do App. Uma mudança no painel abre um
PR e vale depois do merge.

## Instalar pelo painel

A aba **Instalar** leva cinco passos:

1. **Repositório**: lista os repositórios em que o token do painel pode
   escrever (filtrados por `install.owners`, quando definido) e mostra a branch
   base, se o workflow e o `.codemurphy.json` já existem e a versão do
   CodeMurphy que será fixada.
2. **Modelo**: um ponto de partida (Cline Pass DeepSeek com os ajustes que
   funcionam no leadman, OpenAI, Anthropic ou OpenRouter) ou provedor e modelo
   livres, mais um verificador opcional. Cada chave pode ser colada aqui; em
   branco, mantém a que já existe no repositório.
3. **Publicação**: observação (não posta nada), comentários ou aprovar ou
   solicitar alterações pelo score; severidade mínima, runner e idioma. Em
   observação com score, o resumo da execução mostra se o CodeMurphy aprovaria.
4. **Identidade e métricas**: link para instalar o GitHub App no repositório,
   gravação do segredo `CODEMURPHY_APP_PRIVATE_KEY` e da variável
   `CODEMURPHY_APP_CLIENT_ID` com os valores que o painel guarda, e o envio
   opcional de métricas ao PostHog (`POSTHOG_PROJECT_KEY`).
5. **Revisar e abrir PR**: mostra os dois arquivos e abre o PR na branch base.

O PR adiciona `.github/workflows/codemurphy.yml`, no formato do
[exemplo com settings](../examples/github-review-settings.yml), com todo `uses:`
fixado por SHA completo e o comentário `# vX.Y.Z`, e o `.codemurphy.json`. Um
`.codemurphy.json` existente é mantido, a menos que você marque para
substituir; um workflow existente só é trocado se você marcar. A versão vem da
tag `v<versão do painel>` deste repositório ou, sem ela, da tag mais nova a
partir de `v0.8.0` (a primeira com a action `settings`). Para fixar outra, use
`install.action: {"sha": "<40 hex>", "version": "X.Y.Z"}`.

Os secrets são gravados depois que o PR é aberto, pela API do GitHub: cada
valor é criptografado no servidor com a chave pública do repositório (sealed
box do libsodium, implementada em `codemurphy/sealedbox.py` e conferida contra
o libsodium nos testes). O painel não guarda, não registra e não devolve os
valores para a página. Falhas aparecem por item, sem desfazer o PR.

O GitHub não deixa um token instalar um App em um repositório: o assistente
mostra o link de instalação (`https://github.com/apps/<slug>/installations/new`).

Permissões do token fine-grained do painel nos repositórios que serão
instalados: **Contents**, **Pull requests** e **Workflows** de leitura e
escrita (sem *Workflows*, o GitHub recusa o arquivo em `.github/workflows`),
e **Secrets** e **Variables** de leitura e escrita para gravar as chaves.
Repositórios de `install.owners` também abrem na aba Modelos sem reiniciar o
painel; para as métricas por repositório, inclua-os em `repos`.
