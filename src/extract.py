"""Extração de dados via HTTPS GET autenticado e gravação do JSON bruto.

Uso:
    python -m src.extract                       # usa DATA_PATH do .env
    python -m src.extract --param dataInicio=2026-11-01 --param dataFim=2026-11-30
"""
import argparse
import json
import time
from datetime import datetime

import requests

from src import config
from src.auth import ErroLogin, criar_sessao, login, pegar_campo

MAX_TENTATIVAS = 4
MAX_PAGINAS = 10_000


def get_json(session: requests.Session, url: str, params: dict):
    """GET com retry para 429/5xx e novo login (uma vez) em caso de 401."""
    relogou = False
    for tentativa in range(1, MAX_TENTATIVAS + 1):
        try:
            resp = session.get(url, params=params, timeout=config.TIMEOUT)
        except (requests.ConnectionError, requests.Timeout) as e:
            if tentativa == MAX_TENTATIVAS:
                raise
            print(f"  erro de conexão ({e.__class__.__name__}), tentando novamente...")
            time.sleep(2 ** tentativa)
            continue

        if resp.status_code == 401 and not relogou:
            print("  sessão expirada, refazendo login...")
            login(session)
            relogou = True
            continue
        if resp.status_code == 429 or resp.status_code >= 500:
            if tentativa == MAX_TENTATIVAS:
                resp.raise_for_status()
            espera = int(resp.headers.get("Retry-After", 2 ** tentativa))
            print(f"  HTTP {resp.status_code}, aguardando {espera}s...")
            time.sleep(espera)
            continue

        resp.raise_for_status()
        try:
            return resp.json()
        except ValueError:
            raise RuntimeError(
                f"Resposta não é JSON (Content-Type: {resp.headers.get('Content-Type')}). "
                "Confira DATA_PATH ou se o login realmente funcionou."
            )
    raise RuntimeError("Número máximo de tentativas atingido.")


def buscar(session: requests.Session, path: str, params: dict):
    url = config.BASE_URL + path

    if not config.PAGE_PARAM:
        return get_json(session, url, params)

    paginas = []
    pagina = config.PAGE_START
    while pagina < config.PAGE_START + MAX_PAGINAS:
        p = dict(params, **{config.PAGE_PARAM: pagina})
        if config.PAGE_SIZE_PARAM:
            p[config.PAGE_SIZE_PARAM] = config.PAGE_SIZE
        dados = get_json(session, url, p)
        itens = pegar_campo(dados, config.ITEMS_FIELD) if config.ITEMS_FIELD else dados
        qtd = len(itens) if isinstance(itens, list) else 0
        print(f"  página {pagina}: {qtd} registros")
        if qtd == 0:
            break
        paginas.append(dados)
        if config.PAGE_SIZE_PARAM and qtd < config.PAGE_SIZE:
            break
        pagina += 1
    return paginas


def salvar(dados, path: str):
    config.PASTA_SAIDA.mkdir(parents=True, exist_ok=True)
    nome = path.strip("/").replace("/", "_") or "dados"
    arquivo = config.PASTA_SAIDA / f"{nome}_{datetime.now():%Y%m%d_%H%M%S}.json"
    with open(arquivo, "w", encoding="utf-8") as f:
        json.dump(dados, f, ensure_ascii=False, indent=2)
    return arquivo


def main():
    parser = argparse.ArgumentParser(description="Extrai JSON da plataforma via GET autenticado.")
    parser.add_argument("--path", default=None, help="Endpoint (padrão: DATA_PATH do .env)")
    parser.add_argument("--id", type=int, default=None, help="Id do roteiro (usa /api/roteiros/<id>)")
    parser.add_argument("--param", action="append", default=[], help="Parâmetro de consulta chave=valor")
    args = parser.parse_args()

    params = dict(p.split("=", 1) for p in args.param)
    if args.id is not None:
        args.path = f"/api/roteiros/{args.id}"
    if args.path and not args.path.startswith("/api/"):
        raise SystemExit(f"Caminho inválido: {args.path!r} (deve começar com /api/)")

    try:
        session = criar_sessao()
    except ErroLogin as e:
        raise SystemExit(f"ERRO: {e}")
    print("login OK")

    path = args.path or config.DATA_PATH
    print(f"Extraindo {path} ...")
    dados = buscar(session, path, params)
    arquivo = salvar(dados, path)
    print(f"Salvo em: {arquivo}")


if __name__ == "__main__":
    main()
