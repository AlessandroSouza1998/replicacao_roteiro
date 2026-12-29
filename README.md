# Replicador de Roteiros

Aplicação web (Flask) para replicar mídias entre roteiros da plataforma Roteiro.

- **Replicação automática** — vigia um ou mais roteiros de origem e repete, nos destinos de cada grupo, toda alteração feita (inserir, retirar, atualizar, remanejar).
- **Replicação manual** — simula, mostra o plano e grava sob confirmação.
- **Correção de CM ID** — retira o último dígito do CM ID (nunca em PT).
- **Painel de processos** — acompanha tudo ao vivo.

## Regras
- Leva **CH** e **CP** (rede ou local) e **PT só de rede** (R/C).
- **L/PT** (comercial local) nunca é levado, alterado, retirado ou movido.
- A origem (R/C/L) de uma linha do destino nunca é alterada.

## Como rodar
```bash
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy .env.example .env      # preencha USUARIO e SENHA
.venv\Scripts\python app.py # http://127.0.0.1:5000
```
