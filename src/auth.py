"""Login na plataforma e criação de uma requests.Session autenticada."""
import requests

from src import config

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"
)


class ErroLogin(Exception):
    pass


def pegar_campo(dados, caminho: str):
    """Navega em um dict usando caminho separado por ponto (ex.: 'data.token')."""
    for parte in caminho.split("."):
        if not isinstance(dados, dict) or parte not in dados:
            return None
        dados = dados[parte]
    return dados


def login(session: requests.Session) -> None:
    url = config.BASE_URL + config.LOGIN_PATH
    credenciais = {config.LOGIN_USER_FIELD: config.USUARIO, config.LOGIN_PASS_FIELD: config.SENHA}

    if config.LOGIN_FORMAT == "form":
        resp = session.post(url, data=credenciais, timeout=config.TIMEOUT)
    else:
        resp = session.post(url, json=credenciais, timeout=config.TIMEOUT)

    if resp.status_code in (401, 403):
        raise ErroLogin(f"Login recusado (HTTP {resp.status_code}). Verifique usuário/senha.")
    if not resp.ok:
        raise ErroLogin(f"Falha no login: HTTP {resp.status_code}")

    if config.TOKEN_FIELD:
        try:
            token = pegar_campo(resp.json(), config.TOKEN_FIELD)
        except ValueError:
            token = None
        if not token:
            raise ErroLogin(f"Token não encontrado na resposta do login (campo '{config.TOKEN_FIELD}').")
        session.headers["Authorization"] = f"Bearer {token}"
    elif not session.cookies:
        raise ErroLogin("Login retornou sucesso, mas nenhum cookie de sessão foi recebido.")


def criar_sessao() -> requests.Session:
    config.validar()
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json"})
    login(session)
    return session


if __name__ == "__main__":
    try:
        criar_sessao()
        print("login OK")
    except ErroLogin as e:
        raise SystemExit(f"ERRO: {e}")
