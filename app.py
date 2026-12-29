"""Interface web do processo de replicação de roteiros.

Uso local:   .venv\\Scripts\\python app.py   ->  http://127.0.0.1:5000
Produção:    gunicorn wsgi:app  (ver render.yaml)
"""
import hmac
import json
import os
import threading
import time
import uuid
from datetime import datetime, timedelta

from flask import Flask, abort, flash, jsonify, redirect, render_template, request, session, url_for

from collections import Counter

from src import config, corrigir_cm
from src.auth import criar_sessao
from src.extract import get_json
from src.monitor import Monitor, carregar_estados
from src.sincronizar import aplicar_sync as aplicar, assinatura_plano, preparar_sync as preparar

app = Flask(__name__)
app.secret_key = config.SECRET_KEY or os.urandom(24)
EM_PRODUCAO = bool(os.getenv("RENDER") or os.getenv("VERCEL"))   # definidos pelo Render / pela Vercel
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_SECURE=EM_PRODUCAO,
                  PERMANENT_SESSION_LIFETIME=timedelta(hours=12))


# ------------------------------------------------------------------ acesso (login)
LIVRES = {"login", "static", "saude"}


@app.before_request
def exigir_login():
    if request.endpoint in LIVRES:
        return None
    if not config.APP_SENHA:
        if EM_PRODUCAO:   # publicado sem senha: nunca deixar aberto
            return ("Acesso bloqueado: configure APP_USUARIO e APP_SENHA nas variáveis de ambiente do serviço.", 503)
        return None       # uso local (127.0.0.1) sem senha configurada
    if session.get("logado"):
        return None
    if request.path.startswith("/api/"):
        return jsonify({"erro": "não autenticado"}), 401
    return redirect(url_for("login", proximo=request.full_path if request.method == "GET" else None))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        u, s = request.form.get("usuario", ""), request.form.get("senha", "")
        ok = (config.APP_SENHA and hmac.compare_digest(u.encode(), config.APP_USUARIO.encode())
              and hmac.compare_digest(s.encode(), config.APP_SENHA.encode()))
        if ok:
            session.clear()
            session.permanent = True
            session["logado"] = True
            destino = request.args.get("proximo") or ""
            return redirect(destino if destino.startswith("/") and not destino.startswith("//") else url_for("painel"))
        time.sleep(1.5)   # freia tentativas repetidas
        flash("Usuário ou senha inválidos.", "erro")
    return render_template("login.html")


@app.get("/sair")
def sair():
    session.clear()
    return redirect(url_for("login"))


@app.get("/saude")
def saude():
    return jsonify({"ok": True, "grupos_ativos": len(monitores_ativos())})

SIMULACOES = {}           # sim_id -> {origem, destinos, preps, erros, gerado_em}
EXECUCOES = {}            # job_id -> estado da execução
MONITORES = {}            # mon_id -> Monitor
TRAVA = threading.Lock()  # só uma gravação por vez (execução manual ou ciclo do monitor)
PALAVRA_CONFIRMACAO = "EXECUTAR"


def monitores_ativos():
    """Grupos de replicação automática ligados: [(mon_id, Monitor)]. Vários podem rodar ao mesmo tempo."""
    return [(mid, m) for mid, m in MONITORES.items() if m.is_alive() and m.status not in ("parado", "falhou")]


def monitor_ativo():
    ativos = monitores_ativos()
    return ativos[0] if ativos else None


def roteiros_em_uso():
    """{roteiro: (papel, mon_id, origem)} para todos os grupos ligados."""
    uso = {}
    for mid, m in monitores_ativos():
        uso[m.origem] = ("origem", mid, m.origem)
        for d in m.destinos:
            uso[d] = ("destino", mid, m.origem)
    return uso


@app.context_processor
def contexto_global():
    grupos = [{"id": mid, "origem": m.origem, "nome_origem": m.nome_origem, "destinos": m.destinos, "status": m.status, "nomes": m.nomes}
              for mid, m in monitores_ativos()]
    return {"monitor_ativo": grupos[0] if grupos else None, "grupos_ativos": grupos, "login_ativo": bool(config.APP_SENHA)}


# ------------------------------------------------------------------ utilitários
def assinatura(prep):
    """Identifica o plano revisado (atualizar/inserir/retirar); garante que a execução é a mesma da simulação."""
    return json.dumps(assinatura_plano(prep), ensure_ascii=False, sort_keys=True)


def execucao_ativa():
    return next((j for j in EXECUCOES.values() if j["status"] == "executando"), None)


def descrever_ancora(ins, dest_itens):
    a = ins["ancora"]
    if a["tipo"] == "inserido":
        return f"mídia #{a['seq'] + 1} (inserida)"
    it = dest_itens.get(a["item_id"])
    return f"{it['cm_id']} — {it['titulo_midia']}" if it else a["item_id"]


def ler_ids(valores):
    ids = []
    for v in valores:
        try:
            i = int(v)
        except (TypeError, ValueError):
            continue
        if i not in ids:
            ids.append(i)
    return ids


def simular_todos(session, origem, destinos):
    """Roda a simulação para cada destino. Erros de um destino não impedem os demais."""
    preps, erros = {}, {}
    for did in destinos:
        try:
            preps[did] = preparar(session, origem, did)
        except Exception as e:
            erros[did] = str(e)
    orig = next(iter(preps.values()))["orig"] if preps else None
    if orig is None and not erros.get(origem):
        orig = get_json(session, f"{config.BASE_URL}/api/roteiros/{origem}", {})
    return {"origem": origem, "orig": orig, "destinos": destinos, "preps": preps, "erros": erros,
            "gerado_em": datetime.now().strftime("%d/%m/%Y %H:%M:%S")}


def nova_simulacao(origem, destinos):
    sim = simular_todos(criar_sessao(), origem, destinos)
    sim_id = uuid.uuid4().hex[:12]
    SIMULACOES[sim_id] = sim
    return sim_id, sim


# ------------------------------------------------------------------ tela 1: seleção
@app.get("/")
def painel():
    return render_template("painel.html", secao="painel")


@app.get("/api/processos")
def processos():
    """Tudo o que está rodando ou rodou nesta sessão do servidor: replicação automática, execuções manuais e correções."""
    grupos = []
    for mid, m in sorted(MONITORES.items(), key=lambda x: x[1].inicio, reverse=True)[:12]:
        e = m.estado()
        grupos.append({"id": mid, "url": url_for("monitor", mon_id=mid), "parar": url_for("monitor_parar", mon_id=mid),
                       "vivo": m.is_alive() and m.status not in ("parado", "falhou"),
                       **{k: e[k] for k in ("status", "origem", "nome_origem", "destinos", "nomes", "ciclos", "inicio",
                                            "ultima_verificacao", "totais", "intervalo")},
                       "eventos": [ev for ev in e["eventos"] if ev["tipo"] != "info"][:4] or e["eventos"][:2]})
    execs = [{"id": j["id"], "url": url_for("execucao", job_id=j["id"]), "status": j["status"], "inicio": j["inicio"],
              "origem": j["origem"], "destinos": [{k: d[k] for k in ("id", "nome_praca", "data", "status", "feitos", "total")}
                                                 for d in j["destinos"]]}
             for j in list(EXECUCOES.values())[-8:][::-1]]
    cms = [{"id": t["id"], "url": url_for("cm_tarefa", tid=t["id"]), **{k: t[k] for k in ("roteiro", "status", "feitos", "total", "inicio")}}
           for t in list(TAREFAS_CM.values())[-8:][::-1]]
    return jsonify({"grupos": grupos, "execucoes": execs, "cm": cms, "agora": datetime.now().strftime("%H:%M:%S")})


@app.get("/manual")
def index():
    try:
        roteiros = get_json(criar_sessao(), f"{config.BASE_URL}/api/roteiros", {})
    except Exception as e:
        return render_template("erro.html", titulo="Não foi possível acessar a plataforma", mensagem=str(e)), 502
    roteiros = sorted(roteiros, key=lambda r: r["id"], reverse=True)
    datas = sorted({r["data"] for r in roteiros}, key=lambda d: datetime.strptime(d, "%d/%m/%Y"), reverse=True)
    return render_template("index.html", roteiros=roteiros, datas=datas, ativa=execucao_ativa(),
                           origem=request.args.get("origem", ""),
                           destinos=[str(d) for d in ler_ids(request.args.getlist("destino"))],
                           carregado_em=datetime.now().strftime("%H:%M:%S"))


@app.post("/simular")
def simular():
    origem = (ler_ids([request.form.get("origem")]) or [None])[0]
    destinos = [d for d in ler_ids(request.form.getlist("destino")) if d != origem]
    if origem is None or not destinos:
        flash("Selecione o roteiro de origem e pelo menos um roteiro de destino (diferente da origem).", "erro")
        return redirect(url_for("index", origem=origem or "", destino=destinos))
    try:
        sim_id, _ = nova_simulacao(origem, destinos)
    except Exception as e:
        return render_template("erro.html", titulo="Falha na simulação", mensagem=str(e)), 502
    return redirect(url_for("simulacao", sim_id=sim_id))


# ------------------------------------------------------------------ tela 2: simulação
@app.get("/simulacao/<sim_id>")
def simulacao(sim_id):
    sim = SIMULACOES.get(sim_id) or abort(404)
    detalhes = []
    for did in sim["destinos"]:
        prep = sim["preps"].get(did)
        if not prep:
            detalhes.append({"id": did, "erro": sim["erros"].get(did, "falha desconhecida")})
            continue
        dest_itens = {it["id"]: it for p in prep["dest"]["programas"] for br in p["breaks"] for it in br["itens"]}
        detalhes.append({"id": did, "p": prep,
                         "insercoes": [{**i, "ancora_desc": descrever_ancora(i, dest_itens)} for i in prep["insercoes"]]})
    return render_template("simulacao.html", sim_id=sim_id, sim=sim, detalhes=detalhes, ativa=execucao_ativa(),
                           palavra=PALAVRA_CONFIRMACAO)


@app.post("/atualizar/<sim_id>")
def atualizar(sim_id):
    """Refaz a simulação com os dados atuais da origem e dos destinos."""
    antiga = SIMULACOES.get(sim_id) or abort(404)
    try:
        novo_id, nova = nova_simulacao(antiga["origem"], antiga["destinos"])
    except Exception as e:
        return render_template("erro.html", titulo="Falha ao atualizar", mensagem=str(e)), 502
    a_antes = (antiga["orig"] or {}).get("atualizado_em")
    a_depois = (nova["orig"] or {}).get("atualizado_em")
    if a_antes and a_depois and a_antes != a_depois:
        flash(f"O roteiro de origem foi alterado (atualizado em {a_antes} → {a_depois}). Plano refeito.", "info")
    else:
        flash("Simulação atualizada com os dados atuais da plataforma.", "info")
    mudaram = [d for d in nova["destinos"] if d in nova["preps"] and d in antiga["preps"]
               and assinatura(nova["preps"][d]) != assinatura(antiga["preps"][d])]
    if mudaram:
        flash("O plano mudou para o(s) destino(s): " + ", ".join(f"#{d}" for d in mudaram), "info")
    return redirect(url_for("simulacao", sim_id=novo_id))


# ------------------------------------------------------------------ execução
@app.post("/executar/<sim_id>")
def executar(sim_id):
    sim = SIMULACOES.get(sim_id) or abort(404)
    uso = roteiros_em_uso()
    conflito = [r for r in [sim["origem"], *sim["destinos"]] if uso.get(r, ("",))[0] == "destino"]
    if conflito:
        flash("Roteiro(s) " + ", ".join(f"#{r}" for r in conflito) + " recebem replicação automática agora. "
              "Pare o grupo correspondente antes de executar manualmente.", "erro")
        return redirect(url_for("simulacao", sim_id=sim_id))
    if request.form.get("confirmacao", "").strip().upper() != PALAVRA_CONFIRMACAO:
        flash(f"Para confirmar, digite {PALAVRA_CONFIRMACAO}.", "erro")
        return redirect(url_for("simulacao", sim_id=sim_id))
    escolhidos = [d for d in ler_ids(request.form.getlist("executar_destino")) if d in sim["preps"]]
    if not escolhidos:
        flash("Marque pelo menos um destino para executar.", "erro")
        return redirect(url_for("simulacao", sim_id=sim_id))

    if not TRAVA.acquire(blocking=False):
        flash("Já existe uma execução em andamento. Aguarde terminar.", "erro")
        return redirect(url_for("simulacao", sim_id=sim_id))
    try:
        session = criar_sessao()
        # refaz o plano no estado atual e confere se é o mesmo que foi revisado
        atual = simular_todos(session, sim["origem"], escolhidos)
        mudaram = [d for d in escolhidos if d not in atual["preps"]
                   or assinatura(atual["preps"][d]) != assinatura(sim["preps"][d])]
        if mudaram:
            TRAVA.release()
            novo_id = uuid.uuid4().hex[:12]
            atual["destinos"] = sim["destinos"]
            atual["preps"] = {**{d: p for d, p in sim["preps"].items() if d not in escolhidos}, **atual["preps"]}
            SIMULACOES[novo_id] = atual
            flash("Origem ou destino mudou desde a simulação (" + ", ".join(f"#{d}" for d in mudaram) +
                  "). Revise o plano atualizado antes de executar.", "erro")
            return redirect(url_for("simulacao", sim_id=novo_id))
    except Exception as e:
        TRAVA.release()
        return render_template("erro.html", titulo="Falha ao preparar a execução", mensagem=str(e)), 502

    job_id = uuid.uuid4().hex[:12]
    job = EXECUCOES[job_id] = {
        "id": job_id, "status": "executando", "inicio": datetime.now().strftime("%H:%M:%S"),
        "origem": {k: atual["orig"][k] for k in ("id", "nome_praca", "data")},
        "destinos": [],
    }
    for d in escolhidos:
        prep = atual["preps"][d]
        job["destinos"].append({
            "id": d, "nome_praca": prep["dest"]["nome_praca"], "data": prep["dest"]["data"],
            "status": "aguardando", "feitos": 0,
            "total": prep["total_ops"],
            "recentes": [], "resultado": None,
        })

    def rodar():
        try:
            for jd in job["destinos"]:
                jd["status"] = "executando"

                def progresso(feitos, _total, reg, jd=jd):
                    jd["feitos"] = feitos
                    jd["recentes"] = ([reg] + jd["recentes"])[:10]

                try:
                    res = aplicar(session, atual["preps"][jd["id"]], progresso)
                    jd["resultado"] = res
                    jd["status"] = "concluido" if res["validacao"]["ok"] and not res["erro"] else "falhou"
                except Exception as e:
                    jd["resultado"] = {"erro": str(e), "validacao": None}
                    jd["status"] = "falhou"
                if jd["status"] == "falhou":   # segurança: interrompe os próximos destinos
                    for resto in job["destinos"]:
                        if resto["status"] == "aguardando":
                            resto["status"] = "cancelado"
                    break
            job["status"] = "concluido" if all(d["status"] == "concluido" for d in job["destinos"]) else "falhou"
        finally:
            TRAVA.release()

    threading.Thread(target=rodar, daemon=True).start()
    return redirect(url_for("execucao", job_id=job_id))


# ------------------------------------------------------------------ tela 3: execução
@app.get("/execucao/<job_id>")
def execucao(job_id):
    job = EXECUCOES.get(job_id) or abort(404)
    return render_template("execucao.html", job=job)


@app.get("/api/execucao/<job_id>")
def execucao_status(job_id):
    job = EXECUCOES.get(job_id) or abort(404)
    return jsonify({"status": job["status"], "destinos": job["destinos"]})


# ------------------------------------------------------------------ replicação automática (monitor em tempo real)
@app.get("/automatica")
def automatica():
    try:
        roteiros = get_json(criar_sessao(), f"{config.BASE_URL}/api/roteiros", {})
    except Exception as e:
        return render_template("erro.html", titulo="Não foi possível acessar a plataforma", mensagem=str(e)), 502
    roteiros = sorted(roteiros, key=lambda r: r["id"], reverse=True)
    datas = sorted({r["data"] for r in roteiros}, key=lambda d: datetime.strptime(d, "%d/%m/%Y"), reverse=True)
    uso = {r: {"papel": p, "origem": o} for r, (p, _, o) in roteiros_em_uso().items()}
    return render_template("automatica.html", roteiros=roteiros, datas=datas, intervalo=5, uso=uso)


def retomar_automatica():
    """Ao subir o servidor: se havia replicação automática ligada, retoma do estado salvo."""
    for s in carregar_estados():
        mon_id = uuid.uuid4().hex[:12]
        m = MONITORES[mon_id] = Monitor(s["origem"], s["destinos"], s.get("intervalo", 5), TRAVA, salvo=s)
        m.start()
        print(f"Replicacao automatica retomada: origem #{s['origem']} -> destinos {s['destinos']}")


@app.post("/monitor/iniciar")
def monitor_iniciar():
    origem = (ler_ids([request.form.get("origem")]) or [None])[0]
    destinos = [d for d in ler_ids(request.form.getlist("destino")) if d != origem]
    intervalo = request.form.get("intervalo", "5").strip()
    intervalo = int(intervalo) if intervalo.isdigit() else 5
    if origem is None or not destinos:
        flash("Selecione o roteiro principal (origem) e pelo menos um destino.", "erro")
        return redirect(url_for("automatica"))
    if request.form.get("confirmacao", "").strip().upper() != PALAVRA_CONFIRMACAO:
        flash(f"Para iniciar o monitoramento (que grava automaticamente), digite {PALAVRA_CONFIRMACAO}.", "erro")
        return redirect(request.referrer or url_for("automatica"))
    # vários grupos podem rodar juntos, mas cada roteiro só pode estar em UM grupo
    # (destino em dois grupos = duas origens gravando nele; origem que é destino de outro = replicação em cascata)
    uso = roteiros_em_uso()
    problemas = []
    if origem in uso:
        papel, _, o = uso[origem]
        problemas.append(f"#{origem} já é {'origem' if papel == 'origem' else f'destino do grupo da origem #{o}'}")
    for d in destinos:
        if d in uso:
            papel, _, o = uso[d]
            problemas.append(f"#{d} já é {'origem de outro grupo' if papel == 'origem' else f'destino do grupo da origem #{o}'}")
    if problemas:
        flash("Não foi possível ligar este grupo: " + "; ".join(problemas) +
              ". Cada roteiro só pode participar de um grupo de replicação automática.", "erro")
        return redirect(url_for("automatica"))
    if execucao_ativa():
        flash("Há uma execução manual em andamento. Aguarde terminar.", "erro")
        return redirect(url_for("index", origem=origem, destino=destinos))
    mon_id = uuid.uuid4().hex[:12]
    m = MONITORES[mon_id] = Monitor(origem, destinos, intervalo, TRAVA)
    m.start()
    return redirect(url_for("monitor", mon_id=mon_id))


@app.get("/monitor/<mon_id>")
def monitor(mon_id):
    m = MONITORES.get(mon_id) or abort(404)
    return render_template("monitor.html", mon_id=mon_id, m=m.estado())


@app.post("/monitor/<mon_id>/parar")
def monitor_parar(mon_id):
    m = MONITORES.get(mon_id) or abort(404)
    m.parar()
    flash(f"Replicação automática da origem #{m.origem} sendo parada (termina o ciclo em andamento, se houver).", "info")
    return redirect(request.referrer or url_for("monitor", mon_id=mon_id))


@app.get("/api/monitor/<mon_id>")
def monitor_status(mon_id):
    m = MONITORES.get(mon_id) or abort(404)
    return jsonify(m.estado())


# ------------------------------------------------------------------ correção de CM ID
CORRECOES = {}   # cid -> {roteiro, rot, plano, modo, origens, gerado_em}
TAREFAS_CM = {}  # tid -> estado da gravação


def planejar_cm(rid, todos, origens):
    rot = corrigir_cm.ler_roteiro(criar_sessao(), rid)
    plano = corrigir_cm.planejar(rot, todos, set(origens))
    total = sum(1 for _ in corrigir_cm.linhas(rot))
    return {"roteiro": rid, "rot": rot, "plano": plano, "todos": todos, "origens": origens, "total": total,
            "por_origem": dict(Counter(x["origem"] for x in plano)),
            "comerciais_bloqueados": corrigir_cm.comerciais_ignorados(rot, todos, set(origens)),
            "gerado_em": datetime.now().strftime("%d/%m/%Y %H:%M:%S")}


def assinatura_cm(plano):
    return [(x["item_id"], x["cm_antes"], x["cm_depois"]) for x in plano]


@app.get("/cm")
def cm_index():
    try:
        roteiros = get_json(criar_sessao(), f"{config.BASE_URL}/api/roteiros", {})
    except Exception as e:
        return render_template("erro.html", titulo="Não foi possível acessar a plataforma", mensagem=str(e)), 502
    roteiros = sorted(roteiros, key=lambda r: r["id"], reverse=True)
    return render_template("cm.html", roteiros=roteiros, passo=0)


@app.post("/cm/simular")
def cm_simular():
    rid = (ler_ids([request.form.get("roteiro")]) or [None])[0]
    origens = [o for o in ("L", "R", "C") if o in request.form.getlist("origem")]
    if rid is None or not origens:
        flash("Selecione o roteiro e pelo menos uma origem (Local / Rede).", "erro")
        return redirect(url_for("cm_index"))
    try:
        cor = planejar_cm(rid, request.form.get("modo") == "todos", origens)
    except Exception as e:
        return render_template("erro.html", titulo="Falha ao ler o roteiro", mensagem=str(e)), 502
    cid = uuid.uuid4().hex[:12]
    CORRECOES[cid] = cor
    return redirect(url_for("cm_plano", cid=cid))


@app.get("/cm/plano/<cid>")
def cm_plano(cid):
    cor = CORRECOES.get(cid) or abort(404)
    return render_template("cm_plano.html", cid=cid, c=cor, palavra=PALAVRA_CONFIRMACAO, passo=0,
                           ativa=execucao_ativa())


@app.post("/cm/executar/<cid>")
def cm_executar(cid):
    cor = CORRECOES.get(cid) or abort(404)
    if request.form.get("confirmacao", "").strip().upper() != PALAVRA_CONFIRMACAO:
        flash(f"Para confirmar, digite {PALAVRA_CONFIRMACAO}.", "erro")
        return redirect(url_for("cm_plano", cid=cid))
    if cor["roteiro"] in roteiros_em_uso():
        flash(f"O roteiro #{cor['roteiro']} está numa replicação automática ligada. Pare o grupo antes de gravar.", "erro")
        return redirect(url_for("cm_plano", cid=cid))
    if not TRAVA.acquire(blocking=False):
        flash("Já existe uma gravação em andamento. Aguarde terminar.", "erro")
        return redirect(url_for("cm_plano", cid=cid))
    try:
        atual = planejar_cm(cor["roteiro"], cor["todos"], cor["origens"])
    except Exception as e:
        TRAVA.release()
        return render_template("erro.html", titulo="Falha ao reler o roteiro", mensagem=str(e)), 502
    if assinatura_cm(atual["plano"]) != assinatura_cm(cor["plano"]):
        TRAVA.release()
        novo = uuid.uuid4().hex[:12]
        CORRECOES[novo] = atual
        flash("O roteiro mudou desde a simulação. Revise a lista atualizada antes de gravar.", "erro")
        return redirect(url_for("cm_plano", cid=novo))

    tid = uuid.uuid4().hex[:12]
    t = TAREFAS_CM[tid] = {"id": tid, "roteiro": cor["roteiro"], "status": "executando", "feitos": 0,
                           "total": len(atual["plano"]), "recentes": [], "resultado": None,
                           "inicio": datetime.now().strftime("%H:%M:%S")}

    def rodar():
        try:
            def prog(n, _total, reg):
                t["feitos"] = n
                t["recentes"] = ([reg] + t["recentes"])[:10]
            res = corrigir_cm.gravar(criar_sessao(), atual["roteiro"], atual["rot"], atual["plano"], prog)
            t["resultado"] = res
            t["status"] = "concluido" if res["validacao"]["ok"] and not res["falhas_http"] else "falhou"
        except Exception as e:
            t["resultado"] = {"erro": str(e)}
            t["status"] = "falhou"
        finally:
            TRAVA.release()

    threading.Thread(target=rodar, daemon=True).start()
    return redirect(url_for("cm_tarefa", tid=tid))


@app.get("/cm/tarefa/<tid>")
def cm_tarefa(tid):
    t = TAREFAS_CM.get(tid) or abort(404)
    return render_template("cm_tarefa.html", t=t, passo=0)


_INICIADO = False


def iniciar():
    """Valida a configuração e retoma os grupos de replicação automática (uma vez por processo)."""
    global _INICIADO
    if _INICIADO:
        return
    _INICIADO = True
    config.validar()
    retomar_automatica()


if __name__ == "__main__":
    import socket
    HOST = os.getenv("HOST", "127.0.0.1").strip() or "127.0.0.1"
    PORTA = int(os.getenv("PORT", "5000") or 5000)
    if HOST not in ("127.0.0.1", "localhost") and not (config.APP_USUARIO and config.APP_SENHA):
        raise SystemExit("Para abrir o sistema para a rede (HOST=" + HOST + "), defina APP_USUARIO e APP_SENHA no .env.")
    # Nunca rodar duas cópias: a segunda retomaria os mesmos grupos automáticos em paralelo.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if s.connect_ex(("127.0.0.1", PORTA)) == 0:
            raise SystemExit(f"Já existe um servidor rodando na porta {PORTA}. Nada foi iniciado.")
    iniciar()
    print(f"Neste computador: http://127.0.0.1:{PORTA}")
    if HOST not in ("127.0.0.1", "localhost"):
        try:
            ip = socket.gethostbyname(socket.gethostname())
        except OSError:
            ip = "<ip-desta-maquina>"
        print(f"Outras máquinas da rede: http://{ip}:{PORTA}  (login: APP_USUARIO / APP_SENHA)")
    app.run(host=HOST, port=PORTA, debug=False, threaded=True)
