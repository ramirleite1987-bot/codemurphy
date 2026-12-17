# Linha de changelog do PR

`codemurphy changelog` (e a action `ramirleite1987-bot/codemurphy/changelog`) confere a linha que o PR
deixa para o histórico de versões de quem usa o produto, por exemplo `Histórico: <frase>`, e a corrige
na descrição do PR quando precisa.

1. Lê a seção `changelog` do arquivo de configuração no branch confiável.
2. Confere a linha sem modelo: tem de existir nos tipos de `required_types`, ter `min_words` palavras,
   no máximo `max_chars` caracteres, nada que bata com `forbidden` (número de PR, ids internos, nomes
   de variáveis) e estar no idioma (`language_words` mais que `foreign_words`). O valor de `none`
   (por exemplo `nenhum`) marca mudança só interna, que não entra no histórico.
3. Com a chave do modelo principal, pergunta ao modelo se a linha diz, para quem usa, o que mudou,
   olhando título, descrição e diff. Se faltar ou estiver errada, o modelo escreve a frase; ela passa
   pela mesma conferência antes de entrar no PR. Uma linha escrita pelo CodeMurphy leva um comentário
   com o hash dela e não volta ao modelo enquanto ninguém a mudar.
4. Com `publish`, grava a linha na descrição do PR. O job falha quando a linha continua faltando ou
   inválida (modelo fora do ar, sem chave, proposta recusada).

```json
"changelog": {
  "marker": "Histórico:",
  "none": "nenhum",
  "language": "Brazilian Portuguese",
  "required_types": ["feat", "fix", "perf", "refactor"],
  "min_words": 6,
  "language_words": ["o", "a", "de", "que", "para", "não"],
  "foreign_words": ["the", "and", "of", "to"],
  "forbidden": ["(?i)\\bPR\\s*#?\\d+", "#\\d+"],
  "instructions": "Regras do projeto para a frase."
}
```

No workflow, a edição feita com o token do workflow não dispara outra execução: o resultado do job é a
conferência. O job precisa de `pull-requests: write`.
