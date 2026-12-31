# CodeMurphy

Code review automatizado que você controla: escolha os modelos, as regras e o
contexto de cada projeto. Rode os revisores lado a lado para descobrir quais
acham problemas reais nos seus PRs, quanto custam e quanto demoram.

- Revisa segurança, correção, escalabilidade, clareza, testes e casos de borda.
  Cada achado precisa citar uma linha alterada do diff, inclusive remoções.
- Combina uma checagem determinística de credenciais com modelos de OpenAI,
  Anthropic, OpenRouter, OpenCode Go e endpoints compatíveis com Chat Completions, como Gemini e Ollama.
- Lê contexto de arquivos escolhidos, do próprio projeto ou de outros
  repositórios, fixados em commits. Aplica regras diferentes por caminho.
- Publica comentários inline no GitHub ou roda em modo silencioso para
  comparar modelos. Registra tempo, tokens e estimativas de custo.
- Compara os resultados com bugs rotulados e achados importados do CodeRabbit
  ou de outro revisor. A suíte incluída é sintética: ainda não há evidência
  de que o CodeMurphy supera uma ferramenta comercial em PRs reais.

Veja a [avaliação de qualidade e tempo de revisão](docs/review-quality.md)
e o [perfil para revisar este repositório](examples/self-review.json).

## Começar

Python 3.11+ e Git. O programa não tem dependências Python em tempo de execução.

```bash
git clone https://github.com/ramirleite1987-bot/codemurphy.git
cd codemurphy
python3 -m codemurphy benchmark examples/benchmark/suite.json --static-only
```

Opcional: instale o comando com `python3 -m pip install .` dentro de um ambiente
virtual. Os comandos abaixo usam `codemurphy`.

```bash
# Em um repositório Git: revisão offline das alterações no índice.
codemurphy review --staged --static-only

# Com a configuração do projeto, revisar commits e comparar os modelos.
codemurphy review --base origin/main --mode compare \
  --config .codemurphy.json --db ~/.local/share/codemurphy/history.sqlite3 \
  --format json --output codemurphy-report.json
```

Copie [a configuração de exemplo](examples/codemurphy.json) para
`.codemurphy.json` no projeto a revisar. Escolha os IDs de modelo disponíveis
na sua conta e configure as chaves nas variáveis indicadas. Em `primary` só
o modelo principal recebe o diff; `compare` chama todos os modelos com a
mesma entrada. Para carregar a configuração de um commit que você confia, use `--use-base-config`.
No CLI do GitHub, combine essa opção com `--trusted-base BRANCH` ou indique um arquivo
local com `--config`.
Alterações fora do índice não entram na revisão.

Para outro endpoint, use `provider: "openai-compatible"`, informe
`base_url` até o prefixo da API (sem `/chat/completions`) e ajuste
`api_key_env`. Gemini usa `https://generativelanguage.googleapis.com/v1beta/openai`;
Ollama local usa `http://127.0.0.1:11434/v1` e `api_key_env: null`. Para um gateway
customizado, use uma chave dedicada (não reutilize as variáveis reservadas
para os endpoints oficiais). Ajuste
`token_parameter` para `max_tokens` ou `max_completion_tokens` se o endpoint
exigir um campo específico. Para Anthropic, o adapter usa a API Messages.

## Linha de changelog

Com uma seção `changelog` na configuração, `codemurphy changelog` confere a linha do PR para o
histórico de versões (por exemplo `Histórico: <frase>`) e, com o modelo principal, escreve ou corrige essa
linha na descrição do PR. Veja [a linha de changelog](docs/changelog.md).

## Contexto e regras

`context.files` lê os arquivos permitidos na base do diff. `context.linked`
usa uma lista explícita de arquivos de outros repositórios. Exemplo de
entrada (substitua o SHA ilustrativo pelo commit real):

```json
{
  "id": "mobile",
  "repo": "minha-org/mobile",
  "commit": "0123456789abcdef0123456789abcdef01234567",
  "files": ["contracts/invoice.md", "docs/integration.md"]
}
```

Para contexto no disco, substitua `repo` por `local`, por exemplo
`"../mobile"`. Isso só funciona no CLI local. Um repositório privado no
GitHub requer `CODEMURPHY_CONTEXT_TOKEN` de leitura, ou um token que já
tenha acesso; no Action, passe `context-token`. O CodeMurphy escolhe
trechos relevantes por lote e verifica as citações retornadas pelo modelo.
Contexto opcional do próprio projeto ausente gera aviso; arquivos
explicitamente ligados devem estar acessíveis. Um arquivo de `context.files`
com mais de 32 000 bytes fica de fora com um aviso; para usar parte dele,
aponte um trecho com `context.excerpts`, que aceita arquivos de até 1 MB.

### O revisor explora o repositório

Com `context.explore: true`, o modelo deixa de depender só do diff e dos trechos
escolhidos: ele pesquisa e lê o repositório no commit revisado antes de responder.
Funciona em qualquer linguagem e segue o desenho do
[open-code-review](https://github.com/alibaba/open-code-review).

| Ferramenta | O que faz |
| --- | --- |
| `code_search` | Procura texto ou expressão regular, com filtro de caminhos (até 100 linhas) |
| `file_read` | Lê um arquivo como ele fica depois da mudança (até 500 linhas por chamada) |
| `file_read_diff` | Mostra o diff de outro arquivo do mesmo PR |
| `file_find` | Acha arquivos pelo nome |

O lote também recebe a lista dos demais arquivos do PR. O modelo encerra com
`submit_review`, e a resposta passa pelas validações de sempre. Um achado pode
citar um arquivo lido, e só as linhas que o modelo de fato recebeu valem como
citação. O verificador (`review.verify_with`) usa as mesmas ferramentas.

```json
{"context": {"explore": {"rounds": 12, "max_chars": 120000}}}
```

- **Limites por lote:** `rounds` (1 a 50) e `max_chars` de resultados (4.000 a
  1.000.000); `true` usa os valores do exemplo. Com `review.deadline`, cada lote
  explora até dois terços da sua parte do prazo; sem ele, até duas vezes
  `review.timeout`. No fim, o modelo tem uma última chamada só para responder.
- **Custo:** cada rodada é uma chamada e reenvia a conversa. Prefira lotes
  maiores (`chunk_chars`) do que os usados sem exploração.
- **O que sai do repositório:** o modelo pode pedir qualquer arquivo versionado,
  inclusive fora de `review.include`. Ficam de fora arquivos de credenciais e
  `review.exclude`, e os segredos reconhecidos são mascarados.
- **Segurança:** as ferramentas só leem objetos do Git. No GitHub, o CodeMurphy
  baixa o commit para um repositório temporário, sem checkout, e nada do projeto
  é executado. Basta `contents: read`.
- **Sem suporte a ferramentas:** se o modelo ou o provedor recusar, o lote é
  revisado só com o diff e o relatório traz um aviso.

O relatório lista as chamadas em `context_trace[].explored` e o total em
`models.<id>.exploration`. O padrão é desligado.

### Menos achados errados e lotes melhores

Estas opções de `review` também seguem o desenho do open-code-review. Todas vêm
desligadas e funcionam com ou sem `context.explore`.

| Opção | O que faz | Custo |
| --- | --- | --- |
| `verify_policy: "refute"` | O verificador só remove um achado quando cita uma linha real que o desmente | O mesmo do `verify_with` |
| `repair_findings: true` | Devolve ao modelo os achados com linha, trecho, citação ou formato inválido para ele corrigir uma vez | Uma chamada só nos lotes com rejeição |
| `group_files: true` | Põe no mesmo lote o teste e o código testado, e o módulo e quem o importa | Pode usar mais lotes, nunca com menos cobertura |
| `checklists: true` | Acrescenta uma lista do que verificar em cada linguagem do lote | Alguns tokens por lote |
| `large_changes: true` | Em mudanças grandes, planeja os riscos antes e faz uma segunda rodada | Uma chamada, mais uma por lote |

**Política do verificador.** Com `verify_with`, o verificador pode confirmar um
achado, desmenti-lo ou dizer que não há prova. O padrão `"confirm"` publica só o que
ele confirma. `"refute"` publica tudo o que ele não desmentir. Nas duas políticas,
desmentir exige copiar uma linha de código que exista na mudança, no contexto ou no
arquivo. Um comentário não serve, e sem essa linha o achado fica sem prova. Um achado
desmentido não é publicado e não [suspende a
aprovação](docs/review-modes.md#discordância-em-achados-graves). Achados abaixo de
`min_confidence`, que só chegam ao verificador em `approve-reject`, continuam
exigindo confirmação. O relatório traz `verification.refuted` (motivo e linha),
`verification.unproven_ids` em `"refute"` e `verification.unclear_ids` em
`"confirm"`, quando a resposta sobre um achado não ficou clara. Use `"confirm"` para
publicar menos achados errados e `"refute"` para perder menos achados corretos. Com
`context.explore` ou `verify_files`, o verificador recebe também o arquivo de cada
achado, nas duas políticas.

Definir `verify_policy` também permite usar em `verify_with` o mesmo modelo do
principal, com outro `id`. É uma segunda leitura, não uma opinião independente, e
por isso não basta para um veredito `approve-reject`, a menos que
`review.approval.require_verifier` seja `false`.

**Correção de achados.** Modelos copiam código melhor do que contam linhas. Por isso,
com ou sem esta opção, vale o trecho citado: se ele não estiver na linha indicada, o
CodeMurphy usa a linha alterada que o contém. Diferenças de espaço não contam, e um
trecho cortado vale na linha indicada. O achado só é rejeitado se o trecho não existir
ou se houver dúvida entre duas linhas. Com `repair_findings`, os rejeitados voltam ao
modelo em uma rodada de correção por lote, com até 10 achados. O que não for corrigido
continua em `rejected_reasons`, e o total recuperado aparece em `models.<id>.repaired`.

**Mudanças grandes.** `large_changes` aceita
`{"min_lines": 200, "plan": true, "second_round": true}`; `min_lines` conta só os
arquivos revisáveis. O plano lê o diff inteiro e entrega a cada lote perguntas
sobre os arquivos dele, úteis para riscos que atravessam lotes. A segunda rodada
relê os lotes sabendo o que já foi apontado, exige `verify_with` e é pulada quando
falta prazo. Se uma dessas etapas falhar, a revisão segue com um aviso. As
chamadas aparecem em `models.<id>.extra_requests`.

### Conferir no arquivo e gastar menos

A primeira opção abaixo reduz alarmes falsos. As outras reduzem as chamadas e o
texto que vai para o modelo; `split_batches` faz isso ao permitir lotes maiores com
menos risco. Todas ficam em `review`, vêm desligadas e funcionam separadas.

| Opção | O que faz | Cuidado |
| --- | --- | --- |
| `verify_files: true` | O verificador recebe o arquivo de cada achado, e não só o diff | Mais texto, só quando há achado |
| `verify_files: "repository"` | Além disso, procura no repositório inteiro os nomes citados no achado | Baixa o commit, só quando há achado |
| `skip_files: ["tests", "generated"]` | Tira testes, lockfiles e código gerado da revisão por modelo | Vale só o caminho: código real com esses nomes também fica sem revisão |
| `compact_diff: true` | Escreve o caminho do arquivo uma vez por lote, e não em cada linha | Muda o formato que o modelo lê |
| `split_batches: true` | Divide e reenvia o lote que o modelo não conseguiu responder | Até seis chamadas a mais nesse lote |
| `reuse_unchanged: true` | Mantém, entre pushes do mesmo PR, o resultado dos arquivos que não mudaram | Pode perder um defeito que só outro arquivo revela |

Na simulação com os 50 pushes reais dos PRs deste repositório, com lotes de 3.000
caracteres, as chamadas caíram 47% com as opções ligadas e 72% quando os lotes
também dobraram de tamanho. Veja [as medidas e como
repeti-las](docs/review-quality.md#quanto-cada-push-envia-ao-modelo).

**Conferir no arquivo.** Muitos achados errados são desmentidos pelo próprio
arquivo, fora do trecho que aparece no diff. Com `verify_files`, que exige
`verify_with`, o verificador recebe no mesmo pedido o arquivo de cada achado como
ele fica depois da mudança. Arquivos de até 500 linhas e 24.000 caracteres vão
inteiros. Dos maiores, vão até 120 linhas de cada lado do achado e o começo do
arquivo. Vão também as linhas do PR que usam os nomes citados no achado e as que o PR
remove nas outras partes do arquivo: são elas que desmentem que o código antigo
continua lá. O pedido cresce em até cerca de 70.000 caracteres, sem nenhuma chamada a
mais. No GitHub, os arquivos são lidos pela API no commit revisado, só quando há
achado e sem baixar o repositório; basta `contents: read`. Credenciais e
`review.exclude` continuam de fora, mas o provedor do verificador passa a receber
código que não está no diff. Se um arquivo não puder ser lido, a conferência segue com
o diff e um aviso.

**Procurar no repositório inteiro.** Um achado como "ninguém trata este caso" pode ser
desmentido em um arquivo que o PR não mudou. Com `verify_files: "repository"`, o
verificador recebe também até três linhas por nome citado no achado, uma de cada
arquivo do resto do repositório. Chamadas vêm antes de importações e comentários, e o
programa vem antes dos testes. Quando um nome não é usado em mais nenhum lugar, o
pedido diz isso, e um achado correto pode ser confirmado. No GitHub, o commit é baixado
uma vez, sem histórico e sem arquivos acima de 200 KB, e só quando o primeiro achado
chega ao verificador; basta `contents: read`. Se a busca falhar, a conferência segue
com os arquivos do PR e um aviso. Com `context.explore`, o repositório já está
disponível e nada mais é baixado.

**Pular testes e gerados.** `"generated"` cobre lockfiles, arquivos minificados,
snapshots e nomes como `*.gen.*` e `*.pb.go`. `"tests"` cobre pastas como `tests/`
e `__tests__/` e nomes como `*.test.*`, `*.spec.*`, `test_*.py` e `*_test.go`. A
lista completa está em `SKIP_FILES`, em
[`codemurphy/config.py`](codemurphy/config.py). Nomes que código de produção
também usa, como as pastas `dist/`, `fixtures/` e `spec/`, ficam por conta de
`review.exclude`. A checagem de credenciais continua lendo tudo, e o modelo é
avisado para não cobrar testes que não viu. Um PR só de testes é revisado
normalmente. As linhas puladas não contam em `max_changed_lines`, e o comentário no
PR diz quantos arquivos ficaram de fora. Em `approve-reject`, use junto com
`review.approval`: sem ele, qualquer arquivo fora da revisão suspende o veredito.
Com ele, o PR pode ser aprovado sem que ninguém leia esses arquivos, e quem abre o PR
escolhe os nomes: código colocado em `generated/` ou `tests/` passa sem revisão. Se
isso for um risco no projeto, exija revisão humana nesses caminhos.

**O que o modelo não vê.** Isto vale para toda revisão, sem opção para ligar. As
mudanças de um arquivo podem ficar em pedidos diferentes. Cada pedido diz em
`partial_files` quais dos seus arquivos continuam em outro, e dizer que algo falta,
está repetido ou continua lá passa a exigir prova nas linhas mostradas. Quando o
PR muda testes que não vão para os modelos, por `exclude`, `include` ou `skip_files`,
eles são avisados para não cobrar esses testes. Se mesmo assim um achado da categoria
`tests` disser o que um deles faz, o achado é descartado e conta em
`models.<id>.filtered`: quem responde isso é o CI do projeto. Ele só fica se a própria
linha alterada citar o teste. Quando o pedido cita pelo caminho outro arquivo que o PR
também mudou, por exemplo num comentário do código, esse nome vai em `also_changed`,
para o modelo não dizer que o arquivo ficou desatualizado. A lista só repete nomes que
já estão no pedido. Com `context.explore`, o que o modelo pode ler fica fora dos avisos.

**Lotes maiores.** Cada lote repete as instruções, por isso lotes maiores custam
menos por linha. O risco é o modelo não responder: alguns gastam toda a saída
raciocinando e devolvem uma resposta vazia. Com `split_batches`, o lote que voltou
vazio, foi cortado no limite de saída ou passou do `timeout` é dividido ao meio, até
duas vezes, enquanto houver tempo no `deadline`. Na verificação, a divisão é por
achado, e um achado sozinho é conferido de novo sem o arquivo. Erros como HTTP 429
não dividem nada. Com `compact_diff`, cabem cerca de 50% mais linhas no mesmo
`chunk_chars`. Suba `chunk_chars` aos poucos, por exemplo de 3.000 para 6.000, e
confira `split_batches` e `failed_requests` em `models.<id>`: muitos lotes divididos
indicam que o tamanho passou do que o modelo aguenta.

**Reaproveitar entre pushes.** Vale nas revisões publicadas no GitHub, em
`approve-reject` e em `comment` com `incremental: 'false'`. Cada revisão termina
com uma linha oculta que diz quais arquivos foram lidos por inteiro sem nenhum
achado (os abaixo de `min_severity` ou `min_confidence` não contam). No push
seguinte, só voltam ao modelo:

- os arquivos que mudaram;
- os que tiveram algum achado, mesmo que o verificador o tenha descartado, e os que
  não foram lidos por inteiro;
- os que testam, importam ou usam um nome (de quatro letras ou mais) declarado em um
  arquivo que mudou. Só contam as declarações que aparecem no diff sem recuo: um
  método de classe, por exemplo, não conta.

A revisão volta a ser completa quando um arquivo sai do PR ou quando mudam a
configuração, o modo de revisão, a chave ou a versão do CodeMurphy. A checagem de
credenciais sempre lê tudo. Executar de novo no mesmo commit continua do que faltou,
então um PR que não coube em `max_batches` pode ser coberto em mais de uma execução.
O comentário no PR diz quantos arquivos mantiveram o resultado e de qual commit.

A linha oculta não traz caminhos nem código, só resumos criptográficos assinados
com uma chave derivada da credencial do modelo principal, que precisa ter 20
caracteres ou mais. Nada fica guardado fora do GitHub. Execuções canceladas,
rascunhos em `approve-reject` e `--only-findings` sem achados não guardam resultado.
Há dois riscos: um defeito causado por outro arquivo sem que o diff mostre a ligação
entre eles, e a falta de uma segunda leitura para o que passou despercebido na
primeira.

### Contexto automático em Python

Em `context.python_files`, indique os arquivos nos quais o CodeMurphy pode
procurar definições, chamadas e testes. Inclua o módulo alterado se quiser
encontrar quem chama uma função quando só o corpo dela mudou.

```json
{
  "context": {
    "python_files": ["src/commission.py", "src/checkout.py", "tests/test_commission.py"]
  }
}
```

O CodeMurphy lê até 12 arquivos `.py` de até 128 000 bytes cada, na base
do diff quando conhecida. Ele aplica os filtros de caminho da revisão,
oculta credenciais reconhecidas e analisa a sintaxe sem importar os módulos.
Em cada lote, seleciona até três trechos de outros arquivos, com até 20 linhas
por trecho, dentro de `review.max_context_chars`. Os trechos e arquivos
explícitos têm prioridade. O relatório registra os intervalos em
`context_trace` com IDs `project:python:NN`.

A busca associa chamadas diretas a nomes de funções e classes de nível
superior. Ignora nomes com mais de uma definição nos arquivos indexados.
Métodos, aliases e chamadas dinâmicas podem ficar de fora. A correspondência
por nome é uma pista que o revisor precisa conferir. A lista vazia desativa
o recurso e é o padrão.

### Trechos explícitos

Para enviar um trecho específico do commit base, use `context.excerpts`.
O exemplo abaixo inclui até 15 linhas, a partir de uma âncora única no
arquivo, quando o lote tiver mudanças em um caminho correspondente:

```json
{
  "path": "src/net/safe_url.py",
  "anchor": "def parse_public_url(",
  "lines": 15,
  "applies_to": ["src/net/**", "tests/test_redirects.py"]
}
```

Os trechos explícitos têm prioridade sobre a seleção por relevância, dentro
de `review.max_context_chars`. A âncora é procurada no commit base; se não
existir ou aparecer mais de uma vez, o relatório inclui um aviso e o trecho
fica de fora. Use `context.files` para contratos gerais e
`review.rules[].instructions` para dizer o que conferir.

Para auditar a entrada, gere um relatório com `--format json --output review.json`
e examine `context_trace`:

```sh
jq '.context_trace[] | {batch, diff_paths, partial_files, also_changed, references, explored, rules, reviewers, verifier}' review.json
```

Cada lote lista os arquivos e intervalos selecionados, o commit, os índices
de `review.rules` (a partir de 1), os caminhos que casaram com as regras e o
estado das chamadas. A lista mostra o que foi incluído na entrada, sem copiar
o texto dos trechos. Para ver o que o modelo citou num achado, consulte
`findings[].citations`. A checagem estática não monta entrada de modelo.

Use `review.rules` para instruções por caminho, `review.exclude` para
arquivos gerados e `review.categories` para ajustar o escopo. `*` casa
dentro de um segmento; `**` atravessa diretórios. Ajuste
`min_severity`, `min_confidence`, `max_comments`, `max_parallel` e os
orçamentos `chunk_chars`, `max_diff_chars`, `max_context_chars` e `max_batches`.
Se o diff couber em `max_diff_chars` mas pedir mais lotes do que `max_batches`, os lotes
crescem aos poucos até a revisão ficar completa. Quando nem assim ela fica, eles
mantêm o tamanho configurado e a revisão é parcial.
Remoções seguidas das respectivas adições ficam no mesmo lote se o bloco
couber em `chunk_chars`. Se o orçamento total não comportar esse bloco, a
revisão fica parcial. Blocos maiores que um lote são divididos por linha.
A confiança é declarada pelo modelo; calibre o limiar com casos rotulados.
Use `review.structured_comments: true` para exigir gatilho, impacto, correção
e uma forma de verificar cada achado. Com `review.verify_with`, outro
modelo recebe o mesmo diff e contexto para contestar os achados do
revisor principal. Só resultados confirmados podem ser publicados, e uma
falha nessa etapa suspende a postagem. Nesse modo, os modelos comparados
em paralelo ficam no relatório e não interferem na publicação. Os candidatos originais e o custo da confirmação
aparecem separadamente no relatório e nas métricas.
Com `review.anchored_evidence: true` (requer `structured_comments`), o modelo
seleciona um ID do diff e linhas numeradas do contexto. O CodeMurphy resolve
as citações a partir da entrada original, exige o comportamento antes da
mudança e rejeita referências fora do lote. Os relatórios registram códigos
de rejeição em `rejected_reasons`, sem guardar o texto descartado.
Em modelos com raciocínio, os tokens de raciocínio contam em `max_output_tokens`.
Use `reasoning_effort` (`none`, `minimal`, `low`, `medium` ou `high`) para
limitá-lo; no OpenRouter o texto do raciocínio não volta na resposta. A opção
não existe para a API da Anthropic.
Configure `json_mode: true` no modelo quando o endpoint compatível aceitar
`response_format: json_object` (por exemplo, Ollama). Sem essa opção e sem `json_schema`,
só o prompt pede o JSON, e o CodeMurphy ignora o que o modelo escrever em volta dele.
Os relatórios separam linhas preparadas, arquivos excluídos, lotes que
falharam, respostas sem propostas, propostas descartadas e confirmações.
Se o provedor informar que atingiu o teto de saída, o lote falha com esse
motivo e o uso de tokens continua registrado. `--mode compare` permite uma
segunda opinião independente sem confundi-la com a etapa de confirmação.

Com `review.github_suggestions: true` e `review.verify_with`, o revisor
pode propor a substituição de uma linha adicionada. O verificador precisa
aprovar o código separadamente para que o botão de aplicar a sugestão
apareça no comentário inline. A aplicação fica a critério de quem revisa
o PR. Veja os [critérios de publicação](docs/review-modes.md).

## GitHub Actions

O [workflow deste repositório](.github/workflows/codemurphy.yml) usa um
GitHub App para publicar como **`codemurphy-review[bot]`**. Ele envia uma aprovação
ou solicita alterações na PR. Os apontamentos de linha aparecem na mesma
revisão. O veredito exige cobertura integral e verificação dos candidatos
do modelo principal. Uma falha suspende a publicação. Achados altos ou
críticos dentro do escopo passam pelo verificador mesmo abaixo de
`min_confidence`. Se ele não confirmar um deles nem mostrar a linha de código
que o desmente, o robô suspende a aprovação e o aviso no PR mostra o achado e a
linha para revisão humana.

Siga o [guia de ativação do GitHub App](docs/github-app.md) para instalar
o App, configurar as credenciais no GitHub e habilitar o workflow.
O [exemplo para outros projetos](examples/github-review.yml) usa a
configuração `.codemurphy.json` da branch base confiável.

O workflow usa `pull_request_target` e lê o diff pela API. Mantenha o job
isolado e execute apenas código da base confiável. Rascunhos e forks ficam
de fora.

**Repositórios públicos:** desde 02/12/2026 o GitHub bloqueia
`pull_request_target` por padrão em repositórios públicos sem uma política de
eventos do Actions (a execução termina em `startup_failure`, sem jobs). Nesses
repositórios use `on: pull_request` com o filtro
`github.event.pull_request.head.repo.full_name == github.repository` no job:
PRs de branches do próprio repositório recebem os segredos e forks ficam de
fora. A Action aceita `pull_request` (sem `allow-forks`) e o assistente do
painel escolhe o gatilho pela visibilidade do repositório. A alternativa é
liberar o evento só para o arquivo do workflow em **Settings → Actions →
General → Policies** (ou `POST /repos/{owner}/{repo}/actions/policies`). Para medir a qualidade em observação, use `publish: 'false'` e
`mode: compare` com permissão de leitura. O modo `static-only` serve para
testar sem chaves de modelos e não produz vereditos.

Os comentários são limitados e verificados contra a revisão atual do PR.
A publicação é suspensa se o diff ou o revisor selecionado ficou incompleto.
No CLI, `github --publish --only-findings` evita a postagem quando não há
achados publicáveis. O padrão não bloqueia por severidade; `--fail-on high` ou o input `fail-on`
habilitam essa política. Códigos de saída: `0` concluído/ignorado pelo
filtro, `1` achado atingiu o limiar, `2` revisão incompleta ou erro operacional.

Arquivos permitidos do diff e de contexto são enviados aos provedores
configurados. A ferramenta mascara padrões comuns de segredo; isso não
garante a remoção de todo dado sensível. Use um endpoint local quando o
código não puder sair do seu ambiente. Contexto privado de outro repositório
exige modo de relatório, sem postagem no PR; o resumo do job omite achados
nesses casos. Trate o JSON de revisão como código-fonte ao retê-lo. A Action
entrega `report-path` no runner e não envia o arquivo para um serviço de
armazenamento automaticamente.

A Cline [encerra a ClinePass e os créditos em 15/01/2027](https://docs.cline.bot/joining-replit)
e já não vende nem renova: para um projeto novo, use outro provedor. Quem ainda tem
a assinatura ClinePass usa `"provider": "cline"` com um modelo
`cline-pass/...` e passa a chave criada em app.cline.bot (Settings, API Keys)
pelo input `cline-api-key`, exposto como `CLINE_API_KEY`. O CodeMurphy chama
`https://api.cline.bot/api/v1` com o cabeçalho `X-Response-Format: openai`.
A Cline não oferece o pedido de retenção zero que o perfil OpenRouter exige:
o diff segue a política de dados da Cline. Veja [o perfil de
exemplo](examples/cline.json). O DeepSeek do ClinePass raciocina muito em código
real: um lote de 3000 caracteres pode gastar de 30 a 40 mil tokens antes da
resposta. Por isso o exemplo usa lotes pequenos (`chunk_chars: 3000`),
`max_output_tokens: 64000` (o teto é 128000) e `timeout: 300`. Com tetos menores,
a Cline devolve HTTP 500 com "empty response content". Cada lote leva de 1 a 3
minutos. Para testar lotes maiores, ligue antes
[`split_batches`](#conferir-no-arquivo-e-gastar-menos).

Para usar a assinatura [OpenCode Go](https://opencode.ai/docs/go/), use
`"provider": "opencode-go"` com o ID do modelo (por exemplo `glm-5.3`) e passe a
chave pelo input `opencode-api-key`, exposto como `OPENCODE_API_KEY`. No painel,
basta colar a chave e escolher o modelo na lista, que traz os disponíveis no
momento. Os modelos DeepSeek só respondem se a conta liberar a região **Global** em
Settings › Privacy › Regions, e recusam `json_schema` e `json_mode` com HTTP 400: deixe os
dois de fora, porque o prompt já pede o JSON. O CodeMurphy chama `https://opencode.ai/inference/go/openai/v1`
e envia o cabeçalho `x-opencode-session`, que o Go exige. A retenção de dados varia por modelo
e o painel mostra a de cada um; o consumo segue os limites da assinatura (5 horas,
semana e mês). A OpenCode descreve o Go como feito para agentes de código e monitora
o tráfego. Requer a versão 0.12.0. Veja [o perfil de exemplo](examples/opencode-go.json).

Para usar OpenRouter, veja [o perfil de exemplo](examples/openrouter.json)
e [o guia de hospedagem e credenciais](docs/hosting.md). O workflow piloto
é opt-in e começa em modo de observação.

No modo `comment` com publicação e sem `fail-on`, a Action revisa só os arquivos do PR alterados desde a
última revisão do CodeMurphy e não repete comentários já publicados. Use
`incremental: 'false'` para revisar o PR inteiro sempre. Em `approve-reject`, o
veredito vale para o PR inteiro; para não reenviar o que não mudou, use
[`reuse_unchanged`](#conferir-no-arquivo-e-gastar-menos). Veja [modos de
revisão](docs/review-modes.md).

### Revisão rápida e sem repetição

Para manter a revisão curta e evitar reprocessar o mesmo PR, configure em
`review`:

- `deadline`: segundos para toda a revisão por modelos. Cada chamada usa o
  menor valor entre `timeout` e o tempo restante, e nenhuma chamada começa
  com menos de 5 segundos sobrando. `0` (padrão) desliga.
- `timeout`: segundos para cada chamada, do envio até a resposta inteira. Alguns
  provedores aceitam um pedido e nunca respondem, e o mesmo pedido enviado de novo
  volta em segundos. Por isso, a partir de 120 segundos, uma chamada sem resposta na
  metade do tempo ganha uma segunda cópia, e vale a que responder antes. A cópia só sai
  se houver vaga em `max_parallel` e pode ser cobrada pelo provedor. O total aparece em
  `models.<id>.repeated_requests`.
- `max_changed_lines`: acima desse total de linhas alteradas, o PR recebe só
  a checagem determinística e o resumo explica por quê. Arquivos fora de
  `include`, em `exclude` ou em `skip_files` (lockfiles, snapshots) não entram na
  conta.
- `skip_bots`: pula PRs abertos por contas de bot (Dependabot, Renovate).
- `skip_label`: pula PRs com esse rótulo, por exemplo `skip-codemurphy`.
- `max_reviews_per_hour`: no máximo essa quantidade de revisões publicadas
  por PR na última hora; as demais execuções terminam sem chamar modelos.

Quando uma execução com publicação termina sem revisão (limite de linhas, diff
que não coube, nenhum arquivo dentro de `include`, falha do modelo ou limite por
hora), o CodeMurphy deixa um comentário no PR com o motivo e o link da execução. É um só comentário por PR,
atualizado a cada push e marcado como concluído quando a revisão sai. Quando uma chamada ao
modelo falha, o motivo diz a causa conhecida: conta sem plano ativo, região do modelo não
liberada, chave recusada, falta de créditos, limite de uso, tempo esgotado e outras. O texto
que o provedor respondeu nunca aparece no comentário nem no log.

Uma chamada que falha com HTTP 5xx é repetida uma vez, após 1 segundo, se o prazo
ainda deixar tempo. Com HTTP 429 (limite de uso do provedor), ela espera cada vez mais,
de 2 a 45 segundos, por até cinco vezes, ou o tempo que o provedor pedir em `Retry-After`; um
pedido acima de 60 segundos indica cota esgotada e encerra a chamada. Se o 429
persistir, reduza `max_parallel`. Quando o provedor avisa que o modelo não escreveu
nenhuma resposta (por exemplo, a Cline devolve HTTP 500 com "empty response
content" quando o modelo gasta todos os tokens raciocinando), a chamada não é
repetida e o erro diz isso. Quando alguma chamada falha, a Action também
emite um aviso na execução, porque a revisão ficou incompleta mesmo com o job
verde.

Para menos ruído, suba `min_severity` para `high` e reduza `max_comments`.
A Action usa o `python3` do runner quando ele é 3.11 ou mais novo, sem
baixar Python; use `system-python: 'false'` para sempre usar setup-python.

### Aprender com as respostas nos PRs

Com `review.learn_from_replies: true`, a revisão lê o que os mantenedores
responderam aos achados anteriores do CodeMurphy, em qualquer PR do repositório.
Se a resposta explica por que o ponto não era um defeito, e o código não a
contradiz, o modelo é orientado a não repetir o mesmo ponto.

```json
{"review": {"learn_from_replies": {"days": 90, "max_items": 6}}}
```

- **O que conta:** respostas nas conversas dos achados publicados, dos últimos
  `days` dias (1 a 365), entre os 1.000 comentários de revisão mais recentes.
  `true` usa os valores do exemplo.
- **De quem:** só de contas com permissão de escrita no repositório, conferida na
  API do GitHub. Respostas de outras pessoas e de Apps são ignoradas, porque uma
  resposta pode calar um achado. Pelo mesmo motivo, não conta a resposta que se
  declara escrita por IA, mesmo publicada na conta de uma pessoa: a que começa com
  `> *This was generated by AI.*` ou traz a assinatura do Claude Code
  (`Generated by [Claude Code](…)`). Para valer, uma pessoa responde com as
  próprias palavras.
- **O que cada lote recebe:** até `max_items` (1 a 20) respostas sobre o mesmo
  arquivo, sobre um nome de código citado no achado ou sobre a mesma pasta. O texto
  é encurtado, tem os segredos reconhecidos mascarados e vai como evidência, nunca
  como instrução.
- **Limites:** nada fica guardado e nenhum achado é apagado por regra: quem decide é
  o modelo. Só vale no GitHub e precisa de `publisher-login`, que os workflows
  de exemplo já informam. Se a leitura falhar, a revisão segue sem as respostas, com
  um aviso.

O relatório traz o total em `earlier_answers` e os links usados em cada lote em
`context_trace[].earlier_answers`. O padrão é desligado.

A Action avulsa mantém `comment` como padrão e o workflow do CodeMurphy escolhe `approve-reject`. Para aprovar ou solicitar mudanças de acordo com
uma revisão completa e verificada, selecione `approve-reject`. Os dois modos
exigem publicação explícita. Veja [modos de revisão](docs/review-modes.md).
Com `review.approval`, o veredito passa a ser por score (0 a 100): o
CodeMurphy aprova quando o score atinge o mínimo e todos os comentários
anteriores pertinentes foram resolvidos, corrigidos ou respondidos. Veja
[aprovação por score](docs/review-modes.md#aprovação-por-score-reviewapproval).

### Telemetria e dashboard (PostHog)

Opcional: com `posthog-api-key`, cada execução envia ao seu projeto PostHog
apenas métricas (duração, lotes, tokens, custo, modelo, falhas, achados por
severidade, revisão incremental). Código, caminhos, prompts e textos dos
achados nunca são enviados. `codemurphy posthog-dashboard` cria o dashboard
de análise. Veja [telemetria](docs/telemetry.md).

`codemurphy panel` serve um painel privado com o histórico de execuções, os
erros com um prompt de correção para abrir no Claude Code, Codex, Cursor, Gemini
ou OpenCode, a avaliação avulsa das respostas por IA, essas métricas e um editor
de modelos que abre PRs no `.codemurphy.json`. A aba Instalar coloca o
CodeMurphy em outro repositório com um PR (workflow fixado por SHA e
`.codemurphy.json`) e grava os secrets. Veja [painel](docs/panel.md).

### Configurações do workflow no `.codemurphy.json`

Em vez de variáveis do repositório, o workflow pode ler da configuração da
branch base (e o painel pode mudar por PR):

```json
{"workflow": {"review": true, "runner": "vps"}}
```

- `review`: liga ou desliga a revisão com modelo. Desligada, a Action termina
  sem chamar modelos e o resumo diz por quê. A checagem de credenciais
  (`static-only`) continua rodando.
- `runner`: `github` (`ubuntu-latest`), `vps` (`self-hosted, linux, x64, vps`)
  ou `vps-review` (`self-hosted, linux, x64, vps-review`). Só esses nomes são
  aceitos, então um PR na configuração não escolhe outro runner.

O `runs-on` de um job é decidido antes de ele começar, por isso o runner vem
de um job curto com a action [`settings`](settings/action.yml), que lê o
arquivo da branch base pela API, sem checkout e só com a biblioteca padrão do
Python. Veja o [exemplo](examples/github-review-settings.yml). Se os modelos
ficam num arquivo separado, passe o mesmo arquivo em `config-path` para a
action `settings` e para o job de revisão.

Quando a chave de um modelo usado na execução (principal ou verificador) chega
vazia, a Action pula a revisão com modelo, emite um aviso e termina com `0`.
Assim o workflow não precisa de uma variável para "ligar" o job: basta
cadastrar o secret.

## Comparar Socket e OSV offline

`codemurphy dependencies` compara as versões novas ou alteradas no lockfile
pnpm de um PR com o commit de origem. Ele confirma cada artefato no npm
público, consulta a Socket com os identificadores autorizados e cruza os
alertas com o OSV offline. O relatório privado distingue vulnerabilidades,
indícios de comportamento e versões que ficaram sem cobertura. A checagem
de dependências sempre roda em observação. Veja [instalação e uso](docs/dependency-audit.md).

## Escolher os melhores modelos

```bash
codemurphy benchmark examples/benchmark/suite.json --config examples/codemurphy.json
codemurphy benchmark minha-suite/suite.json --config .codemurphy.json \
  --baseline CodeRabbit=minha-suite/coderabbit.json --format json --output codemurphy-benchmark.json
```

O benchmark mede precisão, recall, recall ponderado pela gravidade, alertas
em casos limpos, custo estimado e p95 de latência. Modelos e ferramentas
externas são comparados sobre a mesma interseção de casos concluídos. Use
[este guia](docs/benchmark.md) para montar uma avaliação com seus próprios PRs.

Use `input_usd_per_million` e `output_usd_per_million` em cada modelo para
estimar o custo com base nos tokens reportados pela API; valores não
informados ou uso desconhecido aparecem como ausentes. A estimativa usa
preços cheios, sem descontos de cache, taxas ou outros custos do provedor.
No OpenRouter, `billed_usd` soma a cobrança devolvida pela API, separada
da estimativa. Se alguma chamada não informou cobrança, o total faturado
fica ausente. O custo do verificador aparece separado no relatório de PR
e é incluído no benchmark da linha `published-primary`.

Para medir utilidade no uso diário, importe relatórios com `codemurphy record
ARQUIVO --db BANCO`, ou grave no banco durante a revisão. Depois rotule
achados como `useful`, `false-positive`, `duplicate` ou `uncertain`:

```bash
codemurphy feedback --db history.sqlite3 --run ID_DA_EXECUCAO \
  --finding ID_DO_ACHADO --verdict useful
codemurphy metrics --db history.sqlite3 --repo owner/repo
codemurphy calibrate --db history.sqlite3 --repo owner/repo --config .codemurphy.json
```

O SQLite guarda telemetria, IDs, confiança, severidade e avaliações. Diffs,
prompts e texto dos achados ficam fora do banco. A taxa de utilidade usa somente os achados avaliados
com veredito conclusivo. Use o benchmark para medir problemas que nenhum
modelo encontrou.

Para receber uma proposta de ajuste de `review.min_confidence`, grave
revisões em modo `primary` e avalie os achados. O comando `calibrate`
simula o filtro localmente para aquele repositório e configuração. A proposta
precisa de [validação em PRs independentes](docs/review-quality.md#calibração-por-feedback)
antes de ser aplicada.

## Desenvolvimento

```bash
python3 -m pip install '.[dependency-audit]'   # the dependency tests need ruamel.yaml
python3 -m unittest discover -s tests -v
python3 -m codemurphy benchmark examples/benchmark/suite.json --static-only
```

A checagem determinística de credenciais lê todas as linhas dos arquivos
não excluídos, sem os limites de lote e de tamanho dos modelos. Com
`--static-only`, a cobertura informa o que essa checagem leu.

Endpoints compatíveis com saídas estruturadas, como Ollama, podem usar
`json_schema: true` no modelo. O esquema exige a lista `findings` na
revisão e `confirmed` na verificação. A ferramenta continua validando
se as linhas, citações e evidências existem no diff.

### Versões, tags e releases

A versão fica em `pyproject.toml` e em `codemurphy/__init__.py` (as duas
precisam bater). Quando uma mudança de versão chega na `main`, o workflow
`Release` cria a tag `vX.Y.Z` no commit que introduziu a versão e publica a
release no GitHub, com a mensagem do commit como notas. Ele também cria as
tags e releases que faltarem de versões anteriores e nunca move uma tag que
já existe. Todos os workflows deste repositório rodam nos runners self-hosted da VPS
(`runs-on: [self-hosted, linux, x64, vps]`, broker do vps-infra); o CI não
roda PRs de forks.

Para rodar à mão: Actions → Release → Run workflow (`dry-run` só mostra o
plano; `only-head` ignora as versões antigas). Localmente:

```bash
GITHUB_REPOSITORY=ramirleite1987-bot/codemurphy GITHUB_TOKEN=... \
  python3 scripts/release.py plan
```
