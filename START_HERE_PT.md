# Como usar este pacote com o Codex (guia do Matheus)

1. Copie esta pasta inteira para o notebook do trabalho, por exemplo `C:\projetos\d2d-batch-validator`.
2. No PowerShell, entre na pasta e defina a chave do Portkey só para a sessão (não salve em arquivo):
   `$env:PORTKEY_API_KEY = "sua-chave"`
3. Abra o Codex dentro da pasta (`codex`). Ele lê o AGENTS.md sozinho.
4. Mande primeiro esta mensagem:
   "Read AGENTS.md, docs/DESIGN.md and reference/README.md. Do not write code yet. Summarize the plan in 10 lines and list anything unclear."
5. Depois cole uma fase por vez, na ordem: `prompts_for_codex/phase_00_setup.md` até `phase_09_hardening.md`.
   - Cole o conteúdo do arquivo inteiro.
   - No fim de cada fase o Codex responde com o "Report back". Traga esse resumo para o Claude revisar antes da próxima fase.
   - Não traga dados reais de estudo para o Claude: só a resposta do Codex, nomes de arquivos, saídas de teste com os kits fictícios.
6. Se o Codex travar ou fugir do desenho, peça: "Re-read AGENTS.md and docs/DESIGN.md section X and fix it to match."

Ordem e o que cada fase entrega:
- 0 Setup + cliente do Portkey (teste: `d2dv doctor`)
- 1 Entrada, pareamento STY/OPT, manifesto e aprovação
- 2 Motor do lote (fila, paralelo, retomar, pausar, custo)
- 3 Leitura do PDF + OCR (Gemini via Portkey)
- 4 Regras em código + força de prova
- 5 Checagem por IA
- 6 Conferência da IA, segunda opinião, relatório por estudo e JSON organizado
- 7 Resumo e Detalhado do lote, texto da IA, Excel, comparação entre rodadas
- 8 Página local + marcações de revisão
- 9 Teste de carga, comparação com o n8n, gabarito, documentação

Pendências que você manda quando tiver: lista dos 490 campos (número, grupo, caminho, crítico sim/não) para `config/fields.csv`; modelo da segunda opinião; slugs exatos dos modelos no Portkey.
