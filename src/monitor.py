"""Monitor em tempo real: acompanha o roteiro principal (origem) e repete nos destinos APENAS as
alterações feitas nele (inserir, retirar, atualizar, mover), em toda linha exceto L/PT.

Funcionamento:
  - no início tira a foto da origem e casa as linhas com cada destino (nada é gravado);
  - consulta GET /api/roteiros/{origem}/versao a cada N segundos;
  - quando a origem muda: delta foto anterior → atual, aplicado em cada destino, com validação;
  - a foto só avança se todos os destinos validarem; qualquer falha PARA o monitor (segurança).
"""
import json
import threading
import time
from datetime import datetime

from src import config
from src.auth import criar_sessao
from src.extract import get_json
from src.replicar import ler_roteiro
from src import tempo_real as TR

PASTA_ESTADO = config.PASTA_DADOS / "automatica"   # um arquivo por grupo: estado_{origem}.json


def arq_estado(origem):
    return PASTA_ESTADO / f"estado_{origem}.json"


def carregar_estados():
    """Todos os grupos de replicação automática que estavam LIGADOS (para retomar ao subir o servidor)."""
    antigo = PASTA_ESTADO / "estado.json"          # formato antigo (um grupo só) → estado_{origem}.json
    if antigo.exists():
        try:
            with open(antigo, encoding="utf-8") as f:
                origem = json.load(f)["origem"]
            if not arq_estado(origem).exists():
                antigo.replace(arq_estado(origem))
            else:
                antigo.replace(antigo.with_suffix(".antigo"))
        except (OSError, ValueError, KeyError):
            pass
    out = []
    for arq in sorted(PASTA_ESTADO.glob("estado_*.json")):
        try:
            with open(arq, encoding="utf-8") as f:
                s = json.load(f)
        except (OSError, ValueError):
            continue
        if s.get("ativo"):
            out.append(s)
    return out


class Monitor(threading.Thread):
    def __init__(self, origem, destinos, intervalo=5, trava=None, salvo=None):
        super().__init__(daemon=True)
        self.salvo = salvo                  # estado persistido (retomada após reinício do servidor)
        self.origem, self.destinos, self.intervalo = origem, list(destinos), max(3, int(intervalo))
        self.trava = trava or threading.Lock()
        self.parar_evento = threading.Event()
        self.status = "iniciando"           # iniciando | monitorando | replicando | parado | falhou
        self.eventos = []                   # mais recentes primeiro
        self.ciclos = 0
        self.ultima_versao = None
        self.ultima_verificacao = None
        self.inicio = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
        self.totais = {d: {"inseridos": 0, "retirados": 0, "atualizados": 0, "movidos": 0} for d in self.destinos}
        self.fotos, self.mapas = {}, {}
        self.alertados = set()
        self.nomes = {}
        self.nome_origem = ""

    # ------------------------------------------------------------ util
    def evento(self, tipo, msg, destino=None, detalhes=None):
        self.eventos.insert(0, {"hora": datetime.now().strftime("%H:%M:%S"), "tipo": tipo, "msg": msg,
                                "destino": destino, "detalhes": detalhes})
        del self.eventos[300:]

    def parar(self):
        self.parar_evento.set()

    # ------------------------------------------------------------ persistência (retomada automática)
    def persistir(self, ativo=True):
        """Grava origem, destinos e a foto/mapa de cada destino; ao reiniciar o servidor o monitor
        retoma daqui e replica também o que mudou na origem enquanto estava desligado."""
        PASTA_ESTADO.mkdir(parents=True, exist_ok=True)
        arq = arq_estado(self.origem)
        dados = {"ativo": ativo, "origem": self.origem, "destinos": self.destinos, "intervalo": self.intervalo,
                 "nome_origem": self.nome_origem,
                 "nomes": {str(k): v for k, v in self.nomes.items()}, "salvo_em": datetime.now().strftime("%d/%m/%Y %H:%M:%S"),
                 "fotos": {str(d): TR.foto_serializavel(f) for d, f in self.fotos.items()},
                 "mapas": {str(d): m for d, m in self.mapas.items()}}
        tmp = arq.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(dados, f, ensure_ascii=False)
        tmp.replace(arq)

    def estado(self):
        return {"status": self.status, "origem": self.origem, "nome_origem": self.nome_origem, "destinos": self.destinos, "nomes": self.nomes,
                "intervalo": self.intervalo, "ciclos": self.ciclos, "ultima_versao": self.ultima_versao,
                "ultima_verificacao": self.ultima_verificacao, "inicio": self.inicio,
                "totais": self.totais, "eventos": self.eventos[:100]}

    # ------------------------------------------------------------ ciclo
    def versao(self, session):
        return get_json(session, f"{config.BASE_URL}/api/roteiros/{self.origem}/versao", {}).get("atualizado_em")

    def iniciar_estado(self, session):
        if self.salvo:
            s = self.salvo
            self.fotos = {int(d): TR.foto_de_json(f) for d, f in s["fotos"].items()}
            self.mapas = {int(d): m for d, m in s["mapas"].items()}
            self.nomes = {int(d): n for d, n in s.get("nomes", {}).items()}
            self.nome_origem = s.get("nome_origem", "")
            self.ultima_versao = None   # força comparar já a foto salva com a origem atual
            self.evento("info", f"Retomado automaticamente (estado salvo em {s.get('salvo_em')}). "
                                "O que mudou na origem enquanto o servidor estava desligado será replicado agora.")
            return
        while True:   # versão estável antes e depois da foto (nenhuma alteração perdida no início)
            v1 = self.versao(session)
            orig = ler_roteiro(session, self.origem)
            if self.versao(session) == v1:
                break
        self.ultima_versao = v1
        self.nome_origem = f"{orig['nome_praca']} · {orig['data']}"
        f = TR.foto(orig)
        self.mapas = {}
        for did in self.destinos:
            dest = ler_roteiro(session, did)
            self.nomes[did] = f"{dest['nome_praca']} · {dest['data']}"
            self.mapas[did] = TR.montar_mapa(orig, dest)
            self.fotos[did] = f
            TR.salvar_mapa(self.origem, did, self.mapas[did])
            self.evento("info", f"Linhas casadas com a origem: {len(self.mapas[did])}. "
                                "Diferenças que já existiam não serão mexidas.", did)
        self.persistir()

    def confirmar_origens_pendentes(self, session):
        """Linhas antigas do destino ainda sem origem: recebem a confirmação Rede/Local que a origem já tem."""
        with self.trava:
            try:
                fb = TR.foto(ler_roteiro(session, self.origem))
            except Exception as e:   # erro de rede: não é crítico, só não confere as pendências agora
                self.evento("aviso", f"Não foi possível conferir origens pendentes: {e}")
                return True
            for did in self.destinos:
                if self.parar_evento.is_set():
                    return True
                try:
                    res = TR.preencher_origens(session, self.origem, did, fb, self.mapas[did])
                except Exception as e:   # leitura do destino falhou antes de gravar
                    self.evento("aviso", f"Não foi possível conferir origens pendentes: {e}", did)
                    continue
                for p in res["preenchidos"]:
                    self.evento("atualizado", f"{p['programa']} brk {p['break']} · {p['cm_id']} — origem confirmada ({p['origem']}), pendência antiga", did)
                if not res["ok"]:
                    self.evento("erro", f"FALHA ao confirmar origens pendentes — {res['erro'] or 'validação encontrou problemas'}. Monitor parado.",
                                did, {"problemas": res["problemas"][:20], "log": res["arq_log"]})
                    return False
                if res["preenchidos"]:
                    t = self.totais.setdefault(did, {})
                    t["atualizados"] = t.get("atualizados", 0) + len(res["preenchidos"])
                    self.evento("ok", f"{len(res['preenchidos'])} origem(ns) pendente(s) confirmada(s) — validação OK", did, {"log": res["arq_log"]})
        return True

    def replicar(self, session):
        self.status = "replicando"
        self.ciclos += 1
        with self.trava:
            orig = ler_roteiro(session, self.origem)
            self.nome_origem = f"{orig['nome_praca']} · {orig['data']}"
            fb = TR.foto(orig)
            for did in self.destinos:
                if self.parar_evento.is_set():
                    return True
                delta = TR.calcular_delta(self.fotos[did], fb, self.mapas[did])
                n = len(delta["retirar"]) + len(delta["atualizar"]) + len(delta["posicionais"])
                if not n:
                    for a in delta["avisos"]:
                        self.evento("aviso", f"Não replicado: {a['programa']} brk {a['break']} {a['cm_id']} — {a['motivo']}", did)
                    self.fotos[did] = fb
                    self.persistir()
                    continue
                res = TR.aplicar_delta(session, self.origem, did, delta, fb, self.mapas[did])
                for r in res["registros"]:
                    if r.get("http") not in (200, 201):
                        continue
                    tipo = {"atualizar": "atualizado", "inserir": "inserido", "retirar": "retirado", "mover": "movido"}[r["op"]]
                    extra = f" → posição {r['posicao']}" if r.get("posicao") else ""
                    self.evento(tipo, f"{r['programa']} brk {r['break']} · {r['cm_id']}{extra}", did)
                for a in res["avisos"]:
                    self.evento("aviso", f"Não replicado: {a['programa']} brk {a['break']} {a['cm_id']} — {a['motivo']}", did)
                v = res["validacao"]
                t = self.totais[did]
                for k in ("inseridos", "retirados", "atualizados", "movidos"):
                    t[k] = t.get(k, 0) + v[k]
                if res["erro"] or not v["ok"]:
                    self.evento("erro", f"FALHA — {res['erro'] or 'validação encontrou problemas'}. Monitor parado.", did,
                                {"problemas": v["problemas"][:20], "log": res["arq_log"]})
                    return False
                self.fotos[did] = fb   # a foto de cada destino só avança depois da validação OK
                self.persistir()
                self.evento("ok", f"Validação OK — L/PT intactos {v['lpt_antes']} = {v['lpt_depois']}", did, {"log": res["arq_log"]})
        return True

    def run(self):
        try:
            session = criar_sessao()
            self.evento("info", f"Monitor iniciado: origem #{self.origem} → destinos {', '.join('#' + str(d) for d in self.destinos)} "
                                f"(verificação a cada {self.intervalo}s). Replica só as alterações; L/PT nunca.")
            self.iniciar_estado(session)
            if not self.confirmar_origens_pendentes(session):
                self.status = "falhou"
                self.persistir(ativo=False)
                return
            while not self.parar_evento.is_set():
                try:
                    versao = self.versao(session)
                    self.ultima_verificacao = datetime.now().strftime("%H:%M:%S")
                    if versao != self.ultima_versao:
                        if self.ultima_versao is not None:
                            self.evento("info", f"Origem alterada ({self.ultima_versao} → {versao})")
                        if not self.replicar(session):
                            self.status = "falhou"
                            self.persistir(ativo=False)   # falha: não retoma sozinho
                            return
                        self.ultima_versao = versao
                    self.status = "monitorando"
                except Exception as e:  # erro de rede/servidor: registra e tenta no próximo ciclo
                    self.evento("aviso", f"Erro ao consultar/replicar: {e}. Nova tentativa em {self.intervalo}s.")
                    self.status = "monitorando"
                self.parar_evento.wait(self.intervalo)
            self.status = "parado"
            self.persistir(ativo=False)
            self.evento("info", "Monitor parado pelo usuário.")
        except Exception as e:
            self.status = "falhou"
            self.evento("erro", f"Monitor interrompido: {e}")
