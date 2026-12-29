# Card 2 — Replicar mídias de um roteiro para outro (preservando Locais PT)

## Objetivo
Copiar as mídias de um roteiro **origem** para um roteiro **destino**, via API autenticada (Card 1), **sem nunca alterar os comerciais locais (origem `L` + tipo_midia `PT`) que já existem no destino**.

## Fluxo
1. **ANTES** — conta os comerciais locais (L/PT) do destino e registra a posição exata de cada um (programa, break, `posicao_item`, ordem entre os locais do break). Salvo em `data/contagens/locais_pt_<destino>_antes_<ts>.json`.
2. **INSERÇÃO** — insere as mídias da origem no destino casando por **nome do programa + break**.
3. **DEPOIS** — validação: compara o destino real com o **roteiro esperado** (backup + inserções planejadas aplicadas localmente).

## Regras de negócio
1. **Nunca copiar** itens da origem com `origem = "L"` e `tipo_midia = "PT"`.
2. **Nunca alterar/remover** itens do destino — o script só **insere**.
3. **Duplicado → pular**: mesmo `cm_id` já existe no mesmo programa + break do destino.
4. **Posição no break**: ao lado do vizinho correspondente da origem (anterior → `DOWN`; senão seguinte → `UP`; sem nenhum item em comum → final do break).
5. Itens `retirado = true` ou de break cancelado na origem não são copiados.
6. Programa ou break inexistente (ou vazio) no destino → **não cria**, apenas reporta.

## API utilizada (descoberta no front-end; não existe PUT)
| Ação | Chamada |
|---|---|
| Ler roteiro | `GET /api/roteiros/{id}` |
| Inserir ao lado de um item | `POST /api/roteiros/{id}/itens/{item_ref}/criar?ordem_programa=&break_ordem=&posicao_item=&linha=UP\|DOWN` |

Corpo JSON: `{origem, cm_id, titulo_midia, tempo, tipo_midia, cliente_controlador}`.

## Validação final (falha se qualquer item abaixo divergir)
- Quantidade de comerciais L/PT: total e por programa+break.
- Cada comercial L/PT: não removido, mesmo programa/break, mesmos dados, mesma ordem entre os locais e **posição exata = posição esperada**.
- Nenhum L/PT novo surgiu.
- Cada mídia inserida: no programa/break correto e na posição esperada.
- Demais itens originais do destino (Rede, Cobrir, outros) na posição esperada.
- Total de itens = antes + inseridos.

Testado localmente (sem gravar) com 5 cenários: correto → OK; comercial deslocado, comercial removido, mídia em break errado, mídia em posição errada → todos detectados.

## Execução
```
python -m src.replicar --origem 684 --destino 685                         # simulação (não grava)
python -m src.replicar --origem 684 --destino 685 --executar --limite 1   # 1º teste real
python -m src.replicar --origem 684 --destino 685 --executar              # completo
```
`--executar`: backup em `data/backup/`, confirmação "SIM", para no 1º erro, log + validação em `data/logs/`.

## Interface web
```
.venv\Scripts\python app.py     # abre em http://127.0.0.1:5000
```
- `templates/index.html` — seleção de origem/destino (filtro por data e praça).
- `templates/simulacao.html` — contagem dos comerciais locais, plano de inserções, pulados e formulário de execução (limite opcional + confirmação digitando o id do destino).
- `templates/execucao.html` — progresso em tempo real e resultado da validação.
- Antes de executar, o plano é refeito; se o destino mudou desde a simulação, a execução é bloqueada e o plano novo é exibido.
- Só uma execução por vez.

## Simulação 684 → 685
- Destino: **28 comerciais locais** em 16 programas.
- **211 inserções** · 0 L/PT · 64 pulados (42 break inexistente no destino, 21 programa inexistente, 1 retirado).

## Pendências
- 1º teste real com `--limite 1` para confirmar a resposta do `criar`.
