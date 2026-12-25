# Qualidade e tempo de revisão no CodeMurphy

A decisão mais importante para este projeto é quanto do diff o revisor consegue analisar com o contexto certo. Se o limite de entrada corta a alteração, o GitHub pode ficar sem comentário mesmo quando há um problema real. Se o contrato de outro arquivo entra no lote, o modelo pode explicar com precisão uma regra que não se aplica.

## O que testar em cada projeto

O [perfil para o próprio CodeMurphy](../examples/self-review.json) separa publicação no GitHub, interpretação de diffs e cálculo de métricas. Por exemplo, ao tocar em `github.py`, ele fornece o trecho que diz quando suspender um veredito. Ao tocar em `benchmark.py`, fornece a definição das populações comparadas. A seleção usa a versão do contrato no commit de base.

O perfil pede um exemplo concreto, o comportamento anterior, o impacto, a menor correção e um teste. Limita a quatro comentários inline e chama o segundo modelo quando o principal propõe achados elegíveis. A seleção de âncoras e a validação de citações confirmam a localização da evidência. A validade da conclusão ainda depende do raciocínio do revisor.

Exemplo de comentário sobre a espera pelo verificador na versão anterior

> **O verificador pode ficar sem tempo mesmo com uma vaga livre.** Em `compare`, com prazo de 6 s e o principal já concluído, esperar 1,1 s por um modelo secundário deixa menos dos 5 s mínimos para iniciar a confirmação. O PR fica sem revisão publicada. Inicie a confirmação quando o principal terminar. No teste, bloqueie o secundário até o verificador começar e confira que ambos aparecem no relatório.

Para outro projeto, substitua as regras, os caminhos e as âncoras pelos contratos locais. Confira `context_trace` no relatório de uma revisão sem publicação. Um trecho com `applies_to` só pode ser citado por um achado em caminho correspondente, mesmo em um lote misto. O código de rejeição é `context_scope_mismatch`.

## Medidas locais reproduzíveis

Na raiz do repositório com o histórico Git disponível, rode sem credenciais:

```sh
python -m examples.benchmark.replay 20c0f64 examples/codemurphy.json examples/self-review.json
```

A simulação cobre dez commits do histórico principal até `20c0f64`, inclusive. O provedor local responde com uma lista vazia, então a simulação não inclui chamadas ao verificador. Cada mediana de tempo no JSON usa nove execuções de `run_review` com o diff e as referências já carregados. As contagens abaixo correspondem a uma passagem pelos dez diffs.

| Perfil | Linhas alteradas preparadas | Diffs parciais | Chamadas simuladas | Caracteres de sistema e entrada |
| --- | ---: | ---: | ---: | ---: |
| Exemplo geral, 0.7.0 | 3.202 de 4.570 | 3 | 33 | 593.311 |
| Perfil do CodeMurphy, 0.6.3 | 4.081 de 4.570 | 1 | 28 | 639.848 |
| Perfil do CodeMurphy, 0.7.0 | 4.570 de 4.570 | 0 | 31 | 801.887 |

Para reproduzir a linha da versão 0.6.3, execute o mesmo comando com o código e o perfil de `20c0f64`. Nessa versão, o commit `20035da` deixou de fora 489 linhas de testes. A versão 0.7.0 mantém o lote de até 24 mil caracteres, aumenta o orçamento de 160 mil para 240 mil por diff e permite até doze lotes. Também seleciona contexto Python e solicita sugestões aplicáveis. Foram três chamadas simuladas a mais e um aumento de 25,3% nos caracteres de entrada do perfil do projeto. Caracteres não medem tokens faturados, e preparar todas as linhas não garante encontrar todos os bugs.

## Quanto cada push envia ao modelo

As opções de [gastar menos](../README.md#conferir-no-arquivo-e-gastar-menos) dependem de como os PRs crescem, então a medida refaz a revisão de cada push, na ordem em que ocorreram. `pushes.json` traz os 50 pushes que o CI registrou nos PRs 1 a 31 deste repositório. Cada configuração pode ser um arquivo ou o próprio JSON:

```sh
git fetch origin 'refs/pull/*/head:refs/pr/*'
python -m examples.benchmark.pushes examples/benchmark/pushes.json \
  '{"review": {"chunk_chars": 3000, "max_batches": 32, "max_diff_chars": 96000}}' \
  '{"review": {"chunk_chars": 6000, "max_batches": 32, "max_diff_chars": 96000, "skip_files": ["tests", "generated"], "compact_diff": true, "reuse_unchanged": true}}'
```

O comando produz a primeira e a quinta linha da tabela, medida na versão 0.19.0. Cada linha soma uma mudança às anteriores.

| Configuração | Chamadas simuladas | Caracteres de sistema e entrada | Linhas cobertas | Revisões parciais |
| --- | ---: | ---: | ---: | ---: |
| Sem as opções | 985 | 6.516.226 | 23.117 de 34.452 (67%) | 17 de 50 |
| `skip_files` com testes e gerados | 795 | 5.338.635 | 18.370 de 22.901 (80%) | 10 de 50 |
| `compact_diff` | 624 | 4.165.625 | 20.395 de 22.901 (89%) | 4 de 50 |
| `reuse_unchanged` | 524 | 3.490.140 | 20.636 de 22.901 (90%) | 4 de 50 |
| Lotes de 6.000 caracteres | 271 | 2.524.695 | 20.859 de 22.901 (91%) | 4 de 50 |
| Até 192.000 caracteres de diff | 298 | 2.792.817 | 22.901 de 22.901 (100%) | 0 de 50 |

As linhas cobertas incluem as que mantiveram o resultado de um push anterior. O total cai na segunda linha porque `skip_files` tira da revisão 11.551 linhas de testes e arquivos gerados. Sozinhos, `compact_diff` e `reuse_unchanged` reduzem as chamadas em 17% e 10%. Com os limites padrão (12 lotes de 14.000 caracteres e 80.000 por revisão), as três opções juntas levam de 210 para 125 chamadas e de 3.383.997 para 1.884.552 caracteres.

Desde a versão 0.19.0, os lotes crescem sozinhos quando o PR cabe em `max_diff_chars` mas pede mais lotes do que `max_batches`. O ganho aparece quando sobra espaço em `max_diff_chars`. Com lotes de 3.000 caracteres e até 192.000 de diff, as revisões parciais caem de 17 para 4 dos 50 pushes sem as outras opções, e de 5 para nenhuma com elas. As chamadas também caem, de 985 para 925 e de 527 para 509. Os caracteres sobem 10% e 8% em relação à 0.17.2, por dois motivos: mais linhas são lidas, e cada pedido passou a dizer [quais dos seus arquivos continuam em outro](../README.md#conferir-no-arquivo-e-gastar-menos). Esse aviso custa de 2% a 5% dos caracteres: quanto menor o lote, mais pedidos o repetem.

Cuidados ao ler esses números:

- O provedor local responde com uma lista vazia. É o melhor caso para `reuse_unchanged`, porque um arquivo com achado volta ao modelo no push seguinte. Também não há chamadas ao verificador nem lotes divididos.
- Só 19 dos 50 pushes vieram depois do primeiro do seu PR. Onde os PRs recebem mais pushes, o reaproveitamento pesa mais.
- Caracteres não medem tokens cobrados, e a saída do modelo não entra na conta.
- Cobrir uma linha não garante encontrar o defeito dela. Para saber se lotes maiores ou o formato compacto mudam os achados do seu modelo, compare as duas configurações com [`codemurphy benchmark`](benchmark.md).

## Calibração por feedback

Grave revisões em modo `primary` com `--db` ou importe os relatórios JSON com `record`. Classifique os achados com `feedback`, incluindo os úteis. Execute a simulação com o mesmo arquivo de configuração usado na revisão.

```sh
codemurphy calibrate --db history.sqlite3 --repo codemurphy --config examples/self-review.json
```

Use o identificador exato de `source.repo`. No GitHub é `owner/repo`. Localmente é o nome da pasta, então mantenha bancos separados para projetos locais homônimos. A consulta usa o hash da política, incluindo modelos, endpoints e seletores de contexto, e a versão do prompt. Mudanças no conteúdo dos arquivos ou em um modelo servido sob o mesmo nome podem ocorrer sem mudar a política.

- A simulação usa achados finais exclusivos do modelo principal em modo `primary`. Exclui a checagem estática e o modo `compare`, que pode combinar resultados com confianças diferentes.
- O SQLite passa a registrar também confiança, severidade, hash da configuração, versão do prompt, categoria e índices das regras aplicáveis. Os caminhos e as instruções dessas regras ficam fora do banco. Os votos antigos continuam em `metrics`. Achados sem pontuação ou com o hash antigo ficam fora da calibração.
- O comando procura o menor limiar acima do atual, em centésimos, que teria filtrado falsos positivos de severidade baixa ou média em pelo menos três entradas distintas. Exige também achados úteis em pelo menos três entradas distintas. A identidade é `input_sha256`. Repetir o mesmo diff com a mesma entrada não amplia essa contagem.
- Qualquer achado útil, duplicado, incerto, sem voto ou de severidade alta ou crítica no conjunto avaliado limita o aumento. Se faltar evidência, `proposal` vem como `null`. Um resultado `validate_on_holdout` inclui o trecho de configuração proposto e o número de falsos positivos que teriam sido filtrados.

`recurring_false_positives` mostra as categorias com falsos positivos em pelo menos três entradas distintas, mesmo quando não há proposta de limiar. Cada categoria traz a contagem em `inputs`. A lista `rules` inclui apenas índices de `review.rules` (a partir de 1) que também atingiram esse mínimo na categoria. A associação exige o caminho exato do achado em `matched_paths`. Um achado pode corresponder a várias regras.

Por exemplo, se `correctness` aparecer com `index` 2 no perfil do CodeMurphy, examine os casos de diff e contexto antes de rever a segunda regra. A coincidência indica onde investigar, sem demonstrar que a regra causou o erro. Alterar o voto com `feedback` atualiza o diagnóstico na próxima execução de `calibrate`.

Três entradas são uma proteção inicial contra repetições. O resultado é uma hipótese para testar em PRs independentes. O comando não treina modelos, edita arquivos de configuração ou mede bugs que o revisor deixou passar. Ele simula o filtro nos achados registrados, sem repetir a verificação, a deduplicação ou a publicação.

## Comparação com outras ferramentas

| Referência consultada | Capacidade observada | Implicação para o CodeMurphy |
| --- | --- | --- |
| [CodeRabbit, configuração de um projeto oficial](https://github.com/coderabbitai/skills/blob/218590c03ecb1eee32e457870d90234656d591e4/.coderabbit.yaml) | Instruções por caminho, revisão incremental e aprendizados locais | Manter as regras no repositório. Usar os votos locais como base para propostas revisáveis. |
| [GitHub Copilot Code Review](https://github.com/github/docs/blob/9fb65586695730468eb620cc391d312f00094793/content/copilot/concepts/agent-capabilities/agent-powered-workflows-and-operations/code-review.md) | Esforço adaptativo e memória por repositório | Usar `review.verify_paths` em modo de comentário para concentrar a segunda opinião em mudanças de maior risco. Hoje, quando configurado, o verificador recebe os candidatos elegíveis do principal por lote, até o limite de 12. |
| [PR-Agent comunitário](https://github.com/The-PR-Agent/pr-agent/blob/c5af43a14fc9830574e37edce3b7a85a31d68555/pr_agent/settings/configuration.toml) | Estado persistente de achados e instruções do repositório | A deduplicação atual evita republicar a mesma linha. Vale medir se ela também oculta regressões distintas em linhas iguais antes de mudar a identidade do achado. |

Para comparar qualidade, reserve uma amostra de PRs reais por projeto, com casos limpos, alterações pequenas e grandes, e falhas rotuladas em revisão humana. Separe os PRs usados para calibrar dos que decidem a adoção. Congele diff, contexto e regras. Inclua termos em português nos rótulos se os revisores responderem em português. As palavras-chave da suíte sintética são majoritariamente em inglês.

Importe os comentários de cada ferramenta [no formato de baseline](benchmark.md). Compare `published-primary` com os comentários efetivamente publicados pelos demais revisores. Examine os casos completos em comum e informe também quantos cada ferramenta deixou de concluir. Valide manualmente os acertos, pois coincidência de linha e palavra-chave pode esconder explicações erradas.

Para adotar uma mudança, confira se preservou os defeitos graves detectados, o recall ponderado e a cobertura. Depois compare precisão, alertas em PRs limpos, utilidade dos comentários e custo por PR. Meça o p95 de ponta a ponta do mesmo evento de início até o resultado disponível, separando primeira revisão de atualização incremental. O tempo local de preparação e a latência por chamada não substituem essa medida.
