"""Leitura das configurações a partir do arquivo .env."""
import os
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parent.parent
load_dotenv(RAIZ / ".env")

# Fuso de Manaus para os horários (a Vercel reserva a variável TZ, então é definido aqui).
os.environ.setdefault("TZ", "America/Manaus")
if hasattr(__import__("time"), "tzset"):
    __import__("time").tzset()


def _get(nome: str, padrao: str = "") -> str:
    return os.getenv(nome, padrao).strip()


BASE_URL = _get("BASE_URL").rstrip("/")
LOGIN_PATH = _get("LOGIN_PATH")
LOGIN_FORMAT = _get("LOGIN_FORMAT", "json").lower()
LOGIN_USER_FIELD = _get("LOGIN_USER_FIELD", "username")
LOGIN_PASS_FIELD = _get("LOGIN_PASS_FIELD", "password")
TOKEN_FIELD = _get("TOKEN_FIELD")
USUARIO = _get("USUARIO")
SENHA = _get("SENHA")

DATA_PATH = _get("DATA_PATH")
PAGE_PARAM = _get("PAGE_PARAM")
PAGE_START = int(_get("PAGE_START", "1") or 1)
PAGE_SIZE_PARAM = _get("PAGE_SIZE_PARAM")
PAGE_SIZE = int(_get("PAGE_SIZE", "100") or 100)
ITEMS_FIELD = _get("ITEMS_FIELD")

# Pasta de dados (backups, logs, planos, estado da replicação automática).
# No Render aponte DATA_DIR para o disco persistente (ex.: /var/data); localmente usa ./data.
# Na Vercel só /tmp aceita escrita (e é temporário).
PASTA_DADOS = Path(_get("DATA_DIR") or ("/tmp/data" if os.getenv("VERCEL") else RAIZ / "data"))
PASTA_SAIDA = PASTA_DADOS / "raw"

# Acesso à aplicação web (tela de login). Obrigatório quando publicada na internet.
APP_USUARIO = _get("APP_USUARIO")
APP_SENHA = _get("APP_SENHA")
SECRET_KEY = _get("SECRET_KEY")
TIMEOUT = 30


class ErroConfiguracao(RuntimeError):
    """Configuração ausente/inválida. É uma Exception comum (não SystemExit) para que a aplicação web
    mostre a mensagem em vez de derrubar o processo (ex.: função serverless na Vercel)."""


def validar() -> None:
    faltando = [n for n in ("BASE_URL", "LOGIN_PATH", "USUARIO", "SENHA", "DATA_PATH") if not globals()[n]]
    if faltando:
        raise ErroConfiguracao(f"Configuração incompleta: faltam as variáveis de ambiente {', '.join(faltando)} "
                               "(no .env local ou nas Environment Variables do serviço).")
    if not BASE_URL.lower().startswith("https://"):
        raise ErroConfiguracao("BASE_URL deve usar HTTPS.")
