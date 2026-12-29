"""Leitura das configurações a partir do arquivo .env."""
import os
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parent.parent
load_dotenv(RAIZ / ".env")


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

PASTA_SAIDA = RAIZ / "data" / "raw"
TIMEOUT = 30


def validar() -> None:
    faltando = [n for n in ("BASE_URL", "LOGIN_PATH", "USUARIO", "SENHA", "DATA_PATH") if not globals()[n]]
    if faltando:
        raise SystemExit(f"Configuração incompleta no .env: {', '.join(faltando)}")
    if not BASE_URL.lower().startswith("https://"):
        raise SystemExit("BASE_URL deve usar HTTPS.")
