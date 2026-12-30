# Replicador de Roteiros

Aplicação web (Flask) para replicar mídias entre roteiros da plataforma Roteiro.

- **Replicação automática** — vigia um ou mais roteiros de origem e repete, nos destinos de cada grupo, toda alteração feita (inserir, retirar, atualizar, remanejar).
- **Replicação manual** — simula, mostra o plano e grava sob confirmação.
- **Correção de CM ID** — retira o último dígito do CM ID (nunca em PT).
- **Painel de processos** — acompanha tudo ao vivo.

## Regras
- Leva **CH** e **CP** (rede ou local) e **PT só de rede** (R/C).
- **L/PT** (comercial local) nunca é levado, alterado, retirado ou movido.
- A origem (R/C/L) de uma linha do destino nunca é alterada. Exceção (replicação automática): linha recém-inserida ainda sem origem recebe nos destinos a mesma confirmação Rede/Local feita na origem — nunca troca uma origem já definida.

## Como rodar
```bash
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy .env.example .env      # preencha USUARIO e SENHA
.venv\Scripts\python app.py # http://127.0.0.1:5000
```

## Deploy no Render
1. No Render: **New + → Blueprint** e selecione este repositório (usa o `render.yaml`).
2. Preencha as variáveis pedidas:
   - `APP_USUARIO` / `APP_SENHA` — login da aplicação (obrigatório; sem eles o site fica bloqueado);
   - `USUARIO` / `SENHA` — conta da plataforma Roteiro.
3. Plano **Starter** (pago): o gratuito desliga sem acesso (a replicação automática pararia) e não tem disco.
4. O disco persistente em `/var/data` guarda backups, logs e o estado dos grupos — eles voltam sozinhos após cada deploy.

Observações:
- Rode sempre com **1 worker** (já configurado): os grupos de replicação automática vivem no processo.
- Não ligue o mesmo grupo no Render e numa máquina local ao mesmo tempo — os dois gravariam nos mesmos destinos.
- Verificação de saúde: `GET /saude`.
