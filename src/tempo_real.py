"""Replicação em tempo real: repete nos destinos APENAS as alterações feitas na origem (roteiro principal).

Regras (decididas pelo usuário em 2026-12-28):
  - Compara a foto anterior da origem com a atual e replica só a diferença: linha nova → inserir,
    linha retirada → retirar, material/duração/título trocado → atualizar, linha movida → remanejar.
  - Escopo (2026-12-28): CH e CP de qualquer origem + PT de REDE (R/C). Nunca L/PT nem outros tipos (VH, CA…).
  - A origem (R/C/L) de uma linha do destino nunca é alterada. Única exceção: linha recém-inserida ainda
    sem origem (não confirmada). Quando o usuário confirma Rede/Local na origem, a mesma confirmação é
    gravada no destino, e só se lá a origem ainda estiver vazia (nunca troca uma origem já definida).
  - L/PT do destino é INVIOLÁVEL: nunca levado, alterado, retirado nem movido (barreira em toda gravação
    e validação após cada ciclo).
  - Só dali em diante: diferenças que já existiam no início não são mexidas.
  - Ao ligar/retomar um grupo: linhas antigas do destino ainda sem origem recebem a confirmação que a origem já tem.
  - Posição: ao lado do vizinho da origem que tem par no destino (anterior → abaixo dele; senão o seguinte → acima).
  - Nunca sobrescreve às cegas: se a linha do destino não corresponde mais à da origem (operador mexeu), pula com aviso.
  - A mesma regra vale na sincronização manual; a Correção de CM ID continua bloqueando todo PT.

Uso (teste):
  python -m src.tempo_real --origem 684 --salvar-foto data/fotos/f.json        # tira a foto da origem
  python -m src.tempo_real --origem 684 --destino 685 --foto data/fotos/f.json  # delta foto → agora (simulação)
  python -m src.tempo_real --origem 684 --destino 685 --foto data/fotos/f.json --executar
"""
import argparse
import json
import time
from collections import Counter
from difflib import SequenceMatcher

from src import config
from src.auth import criar_sessao, login
from src.replicar import (CAMPOS_ITEM, PASTA, agora, chave_prog, eh_comercial_local, ids_itens, itens_ordenados, levavel,
                          ler_roteiro, localizar, post, proibir_comercial_local, salvar_json, validar_comerciais_locais,
                          valor_cmp)

CAMPOS = ("cm_id", "titulo_midia", "tempo", "tipo_midia", "origem", "cliente_controlador")
CAMPOS_ATUALIZAR = ("cm_id", "titulo_midia", "tempo", "tipo_midia")   # origem nunca é alterada; cliente/controlador é carimbado pela plataforma
MOTIVO = "Retirado na origem (roteiro #{o}) - replicação em tempo real"


# ================================================================ regras e barreiras (src/replicar.py)
def replicavel(it):
    """Regra única (manual e automática): CH e CP de qualquer origem + PT de rede (R/C). Nunca L/PT."""
    return levavel(it)


def campos(it):
    return {k: it.get(k) for k in CAMPOS}


# ================================================================ foto da origem
def foto(rot):
    """{id: {prog, ordem_programa, brk, pos, campos, retirado}} + {(prog, brk): [ids na ordem]}."""
    itens, seq = {}, {}
    for p in rot["programas"]:
        kp = chave_prog(p["nome_programa"])
        for br in p["breaks"]:
            k = (kp, br["ordem_break"])
            ordem = itens_ordenados(br)
            seq[k] = [i["id"] for i in ordem]
            for n, i in enumerate(ordem):
                itens[i["id"]] = {"prog": kp, "nome": p["nome_programa"], "brk": br["ordem_break"], "pos": n,
                                  "retirado": bool(i.get("retirado")), "cancelado": bool(br.get("cancelado")), **campos(i)}
    return {"itens": itens, "seq": seq}


def foto_serializavel(f):
    return {"itens": f["itens"], "seq": [[k[0], k[1], v] for k, v in f["seq"].items()]}


def foto_de_json(d):
    return {"itens": d["itens"], "seq": {(a, b): v for a, b, v in d["seq"]}}


def onde(x):
    return (x["prog"], x["brk"])


# ================================================================ mapa origem → destino (montado no início)
def montar_mapa(orig, dest):
    """Casa, break a break, as linhas replicáveis da origem e do destino pelo cm_id (blocos iguais, na ordem)."""
    bd = {(chave_prog(p["nome_programa"]), b["ordem_break"]): b for p in dest["programas"] for b in p["breaks"]}
    mapa = {}
    for p in orig["programas"]:
        for b in p["breaks"]:
            k = (chave_prog(p["nome_programa"]), b["ordem_break"])
            if k not in bd:
                continue
            lo = [i for i in itens_ordenados(b) if replicavel(i)]
            ld = [i for i in itens_ordenados(bd[k]) if replicavel(i)]
            sm = SequenceMatcher(a=[x["cm_id"] for x in lo], b=[x["cm_id"] for x in ld], autojunk=False)
            for bl in sm.get_matching_blocks():
                for n in range(bl.size):
                    mapa[lo[bl.a + n]["id"]] = ld[bl.b + n]["id"]
    return mapa


def arq_mapa(o, d):
    return PASTA / "mapas" / f"tr_{o}_{d}.json"


def salvar_mapa(o, d, mapa):
    salvar_json(mapa, "mapas", f"tr_{o}_{d}.json")


# ================================================================ delta da origem
def calcular_delta(fa, fb, mapa):
    """Operações por id da origem, em ordem de execução: retirar, atualizar e, na ordem da origem, mover/inserir."""
    A, B = fa["itens"], fb["itens"]
    rep = lambda x: x is not None and levavel(x)
    retirar, atualizar, posicionais, avisos = [], [], [], []

    def aviso(x, motivo):
        avisos.append({"programa": x["nome"], "break": x["brk"], "cm_id": x["cm_id"], "motivo": motivo})

    for oid in set(A) | set(B):
        a, b = A.get(oid), B.get(oid)
        ra, rb = rep(a), rep(b)
        if not ra and not rb:
            continue
        if not ra and rb:
            if b["cancelado"]:
                aviso(b, "break cancelado na origem")
            else:
                posicionais.append({"op": "inserir", "oid": oid})
            continue
        if ra and not rb:
            if oid in mapa:
                retirar.append({"op": "retirar", "oid": oid, "antes": a})
            else:
                aviso(a, "retirada na origem, mas a linha não existe no destino")
            continue
        # existe nos dois lados
        if oid not in mapa:
            if campos(a) != campos(b) or onde(a) != onde(b):
                aviso(b, "alterada na origem, mas a linha não existe no destino")
            continue
        dif = [k for k in CAMPOS_ATUALIZAR if valor_cmp(k, a.get(k)) != valor_cmp(k, b.get(k))]
        if confirmou_origem(a, b):
            dif.append("origem")
        if dif:
            atualizar.append({"op": "atualizar", "oid": oid, "antes": a, "dif": dif})
        if onde(a) != onde(b):
            posicionais.append({"op": "mover", "oid": oid, "antes": a})

    # movimento dentro do mesmo break: ordem relativa entre as linhas mapeadas
    for k, ids_b in fb["seq"].items():
        seq_b = [i for i in ids_b if i in mapa and rep(B[i]) and rep(A.get(i)) and onde(A[i]) == k]
        seq_a = [i for i in fa["seq"].get(k, []) if i in set(seq_b)]
        if seq_a == seq_b:
            continue
        sm = SequenceMatcher(a=seq_a, b=seq_b, autojunk=False)
        fixos = {seq_b[bl.b + n] for bl in sm.get_matching_blocks() for n in range(bl.size)}
        for i in seq_b:
            if i not in fixos:
                posicionais.append({"op": "mover", "oid": i, "antes": A[i]})

    # posicionais na ordem da origem (programa/break/posição) para as âncoras encadearem
    ordem_prog = {}
    for k in fb["seq"]:
        ordem_prog.setdefault(k[0], len(ordem_prog))
    posicionais.sort(key=lambda x: (ordem_prog.get(B[x["oid"]]["prog"], 0), B[x["oid"]]["brk"], B[x["oid"]]["pos"]))
    for x in posicionais + atualizar + retirar:
        x["depois"] = B.get(x["oid"])
    return {"retirar": retirar, "atualizar": atualizar, "posicionais": posicionais, "avisos": avisos}


def sem_origem(it):
    """Linha ainda sem origem confirmada (a plataforma pede ao usuário: Rede ou Local)."""
    return not str((it or {}).get("origem") or "").strip()


def confirmou_origem(a, b):
    """Na origem, a linha estava sem origem e o usuário confirmou R, C ou L."""
    return sem_origem(a) and not sem_origem(b)


# ================================================================ gravação
def _patch(session, url, **kw):
    r = session.patch(url, timeout=config.TIMEOUT, **kw)
    if r.status_code == 401:
        login(session)
        r = session.patch(url, timeout=config.TIMEOUT, **kw)
    return r


def breaks_destino(dest):
    return {(chave_prog(p["nome_programa"]), b["ordem_break"]): (p, b) for p in dest["programas"] for b in p["breaks"]}


def item_destino(dest, did):
    loc = localizar(dest, did)
    return loc[2] if loc and not loc[2].get("retirado") else None


def escolher_ancora(fb, oid, mapa, dest, pendentes):
    """Vizinho da origem com par no destino: anterior → DOWN; senão o seguinte → UP."""
    x = fb["itens"][oid]
    seq = fb["seq"][onde(x)]
    i = seq.index(oid)
    bd = breaks_destino(dest)
    _, br_d = bd[onde(x)]
    ids_br = {it["id"] for it in br_d["itens"] if not it.get("retirado")}

    def ok(viz):
        return viz in mapa and viz not in pendentes and mapa[viz] in ids_br and mapa[viz] != mapa.get(oid)

    for viz in reversed(seq[:i]):
        if ok(viz):
            return mapa[viz], "DOWN"
    for viz in seq[i + 1:]:
        if ok(viz):
            return mapa[viz], "UP"
    vivos_d = [it for it in itens_ordenados(br_d) if not it.get("retirado") and it["id"] != mapa.get(oid)]
    if not vivos_d:
        return None, None
    return (vivos_d[0]["id"], "UP") if i == 0 else (vivos_d[-1]["id"], "DOWN")


def conferir_posicao(dest, did, anc, linha):
    loc = localizar(dest, did)
    if not loc:
        return False
    ordem = [i["id"] for i in itens_ordenados(loc[1]) if not i.get("retirado")]
    if did not in ordem or anc not in ordem:
        return False
    j, k = ordem.index(did), ordem.index(anc)
    return j == k + 1 if linha == "DOWN" else j == k - 1


def pendencias_origem(fb, mapa, dest):
    """Pares casados em que a origem já tem Rede/Local confirmado e a linha do destino ainda está sem origem."""
    pend = []
    for oid, did in mapa.items():
        o = fb["itens"].get(oid)
        if not o or o.get("retirado") or not levavel(o) or sem_origem(o):
            continue
        d = item_destino(dest, did)
        if d is None or not sem_origem(d) or valor_cmp("cm_id", d.get("cm_id")) != valor_cmp("cm_id", o.get("cm_id")):
            continue
        if eh_comercial_local({**d, "origem": o["origem"]}):   # nunca criar L/PT
            continue
        pend.append({"oid": oid, "did": did, "origem": o["origem"], "programa": o["nome"], "break": o["brk"], "cm_id": o["cm_id"]})
    return pend


def preencher_origens(session, origem, destino, fb, mapa):
    """Preenche no destino a origem (Rede/Local) das linhas antigas ainda não confirmadas, copiando a da origem.
    Só origem vazia; nunca troca origem já definida; nunca cria L/PT. Backup antes, validação e log depois."""
    antes = ler_roteiro(session, destino)
    pend = pendencias_origem(fb, mapa, antes)
    if not pend:
        return {"preenchidos": [], "erro": None, "ok": True, "problemas": [], "arq_log": None}
    ts = agora()
    bkp = salvar_json(antes, "backup", f"tr_origem_{destino}_{ts}.json")
    feitos, erro = [], None
    try:
        for p in pend:
            r = _patch(session, f"{config.BASE_URL}/api/roteiros/{destino}/itens/{p['did']}/atualizar", json={"origem": p["origem"]})
            if not r.ok:
                raise RuntimeError(f"confirmar origem {p['cm_id']}: HTTP {r.status_code} — {r.text[:300]}")
            feitos.append(p)
            time.sleep(0.2)
    except Exception as e:
        erro = str(e)
    depois = ler_roteiro(session, destino)
    probs = list(validar_comerciais_locais(antes, depois)["problemas"])
    alvo = {p["did"]: p for p in feitos}
    for p in feitos:
        d = item_destino(depois, p["did"])
        if d is None or valor_cmp("origem", d.get("origem")) != valor_cmp("origem", p["origem"]):
            probs.append({"erro": "origem não gravada", "cm_id": p["cm_id"]})
    sig_depois = _assinaturas(depois)
    for did_, sig in _assinaturas(antes).items():   # nada além das linhas pendentes pode mudar
        if did_ in alvo:
            continue
        if sig_depois.get(did_) != sig:
            probs.append({"erro": "linha fora das pendências mudou", "item_id": did_})
            break
    arq_log = salvar_json({"origem": origem, "destino": destino, "ts": ts, "tipo": "confirmar_origem_pendente",
                           "erro": erro, "preenchidos": feitos, "problemas": probs, "arq_backup": str(bkp)},
                          "logs", f"tr_origem_{origem}_{destino}_{ts}.json")
    return {"preenchidos": feitos, "erro": erro, "ok": not erro and not probs, "problemas": probs, "arq_log": str(arq_log)}


def _assinaturas(rot):
    return {i["id"]: ((chave_prog(p["nome_programa"]), b["ordem_break"]), bool(i.get("retirado")), tuple(campos(i).values()))
            for p in rot["programas"] for b in p["breaks"] for i in b.get("itens", [])}


def aplicar_delta(session, origem, destino, delta, fb, mapa, progresso=None):
    """Aplica o delta num destino. Retorna {registros, avisos, erro, validacao, arq_backup, arq_log}."""
    ts = agora()
    antes = ler_roteiro(session, destino)
    bkp = salvar_json(antes, "backup", f"tr_{destino}_{ts}.json")
    dest = antes
    regs, avisos, erro = [], list(delta["avisos"]), None
    feitos = {"retirar": set(), "atualizar": set(), "posicionar": set(), "inseridos": set()}
    bd = breaks_destino(dest)

    def reg(op, x, http=None, **extra):
        b = x.get("depois") or x.get("antes")
        r = {"op": op, "programa": b["nome"], "break": b["brk"], "cm_id": b["cm_id"], "http": http, **extra}
        regs.append(r)
        if progresso:
            progresso(r)
        return r

    def pular(x, motivo):
        b = x.get("depois") or x.get("antes")
        avisos.append({"programa": b["nome"], "break": b["brk"], "cm_id": b["cm_id"], "motivo": motivo})

    try:
        # 1) retirar
        for x in delta["retirar"]:
            did = mapa[x["oid"]]
            d = item_destino(dest, did)
            if d is None:
                pular(x, "linha já não existe no destino"); mapa.pop(x["oid"], None); continue
            proibir_comercial_local(d, "retirar")
            if d.get("cm_id") != x["antes"]["cm_id"]:
                pular(x, f"conflito: no destino a linha está com {d.get('cm_id')} (alterada pelo operador)"); continue
            r = _patch(session, f"{config.BASE_URL}/api/roteiros/{destino}/itens/{did}/retirado",
                       params={"motivo_retirada": MOTIVO.format(o=origem)})
            reg("retirar", x, r.status_code, item_id=did)
            if not r.ok:
                raise RuntimeError(f"retirar {x['antes']['cm_id']}: HTTP {r.status_code} — {r.text[:300]}")
            feitos["retirar"].add(did)
            mapa.pop(x["oid"], None)
            time.sleep(0.2)
        if delta["retirar"]:
            dest = ler_roteiro(session, destino)

        # 2) atualizar (só os campos que mudaram; o destino precisa estar como a origem estava antes)
        for x in delta["atualizar"]:
            did = mapa[x["oid"]]
            d = item_destino(dest, did)
            if d is None:
                pular(x, "linha já não existe no destino"); continue
            proibir_comercial_local(d, "alterar")
            novo = {k: x["depois"][k] for k in x["dif"]}
            if eh_comercial_local({**d, **novo}):
                pular(x, "a linha do destino é local: virar PT a transformaria em L/PT"); continue
            if d.get("cm_id") != x["antes"]["cm_id"]:
                pular(x, f"conflito: no destino a linha está com {d.get('cm_id')} (alterada pelo operador)"); continue
            if "origem" in novo and not sem_origem(d) and valor_cmp("origem", d.get("origem")) != valor_cmp("origem", novo["origem"]):
                avisos.append({"programa": x["depois"]["nome"], "break": x["depois"]["brk"], "cm_id": x["depois"]["cm_id"],
                               "motivo": f"origem já confirmada no destino como {d.get('origem')}; mantida"})
                novo.pop("origem")
            conflito = [k for k in novo if valor_cmp(k, d.get(k)) not in (valor_cmp(k, x["antes"][k]), valor_cmp(k, x["depois"][k]))]
            if conflito:
                pular(x, f"conflito: o destino tem valor próprio em {conflito}; não sobrescrito"); continue
            dados = {k: v for k, v in novo.items() if valor_cmp(k, d.get(k)) != valor_cmp(k, v)}
            if "origem" in dados and not sem_origem(d):
                dados.pop("origem")   # segurança: origem já definida no destino nunca é trocada
            if not dados:
                continue
            r = _patch(session, f"{config.BASE_URL}/api/roteiros/{destino}/itens/{did}/atualizar", json=dados)
            reg("atualizar", x, r.status_code, item_id=did, campos=list(dados))
            if not r.ok:
                raise RuntimeError(f"atualizar {x['antes']['cm_id']}: HTTP {r.status_code} — {r.text[:300]}")
            feitos["atualizar"].add(did)
            time.sleep(0.2)
        if delta["atualizar"]:
            dest = ler_roteiro(session, destino)

        # 3) mover e inserir, na ordem da origem
        pendentes = {x["oid"] for x in delta["posicionais"]}
        for x in delta["posicionais"]:
            oid, b = x["oid"], x["depois"]
            bd = breaks_destino(dest)
            if onde(b) not in bd:
                pular(x, "programa/break inexistente no destino"); pendentes.discard(oid); continue
            if b["cancelado"]:
                pular(x, "break cancelado na origem"); pendentes.discard(oid); continue
            p_d, br_d = bd[onde(b)]
            if x["op"] == "mover":
                did = mapa[oid]
                d = item_destino(dest, did)
                if d is None:
                    pular(x, "linha já não existe no destino"); pendentes.discard(oid); continue
                proibir_comercial_local(d, "remanejar")
                if d.get("cm_id") not in (x["antes"]["cm_id"], b["cm_id"]):
                    pular(x, f"conflito: no destino a linha está com {d.get('cm_id')}"); pendentes.discard(oid); continue
            proibir_comercial_local(b, "levar para o roteiro")
            if not levavel(b):
                pular(x, "fora da regra (só CH, CP e PT de rede)"); pendentes.discard(oid); continue
            pendentes.discard(oid)
            anc, linha = escolher_ancora(fb, oid, mapa, dest, pendentes)
            if anc is None:
                pular(x, "break vazio no destino"); continue
            anc_it = localizar(dest, anc)[2]
            if x["op"] == "mover":
                ordem = [i for i in itens_ordenados(br_d) if i["id"] != did]
                k = next(n for n, i in enumerate(ordem) if i["id"] == anc)
                pos = (k + 2) if linha == "DOWN" else (k + 1)
                params = {"ordem_programa": p_d["ordem_programa"], "break_ordem": br_d["ordem_break"], "posicao_item": pos}
                r = _patch(session, f"{config.BASE_URL}/api/roteiros/{destino}/itens/{did}/remanejar", json={}, params=params)
                rg = reg("mover", x, r.status_code, item_id=did, ancora=anc, linha=linha, posicao=pos)
                if not r.ok:
                    raise RuntimeError(f"remanejar {b['cm_id']}: HTTP {r.status_code} — {r.text[:300]}")
                dest = ler_roteiro(session, destino)
                if not conferir_posicao(dest, did, anc, linha):
                    raise RuntimeError(f"remanejar {b['cm_id']}: linha não ficou {'abaixo' if linha == 'DOWN' else 'acima'} da âncora.")
                feitos["posicionar"].add(did)
            else:
                item = {k: b.get(k) for k in CAMPOS_ITEM}
                params = {"ordem_programa": p_d["ordem_programa"], "break_ordem": br_d["ordem_break"],
                          "posicao_item": anc_it["posicao_item"], "linha": linha}
                ids_antes = ids_itens(dest)
                r = post(session, f"/api/roteiros/{destino}/itens/{anc}/criar", params, item)
                rg = reg("inserir", x, r.status_code, ancora=anc, linha=linha)
                if not r.ok:
                    raise RuntimeError(f"inserir {b['cm_id']}: HTTP {r.status_code} — {r.text[:300]}")
                dest = ler_roteiro(session, destino)
                novos = ids_itens(dest) - ids_antes
                if len(novos) != 1:
                    raise RuntimeError(f"inserir {b['cm_id']}: esperado 1 item novo, encontrados {len(novos)}.")
                did = novos.pop()
                mapa[oid] = did
                rg["item_id"] = did
                if not conferir_posicao(dest, did, anc, linha):
                    raise RuntimeError(f"inserir {b['cm_id']}: linha não ficou {'abaixo' if linha == 'DOWN' else 'acima'} da âncora.")
                feitos["inseridos"].add(did)
            rg["posicao"] = localizar(dest, did)[2]["posicao_item"]
            time.sleep(0.2)
    except Exception as e:
        erro = str(e)

    final = ler_roteiro(session, destino)
    val = validar(antes, final, delta, mapa, feitos)
    salvar_mapa(origem, destino, mapa)
    arq_log = salvar_json({"origem": origem, "destino": destino, "ts": ts, "erro": erro, "validacao": val,
                           "registros": regs, "avisos": avisos}, "logs", f"tr_{origem}_{destino}_{ts}.json")
    return {"registros": regs, "avisos": avisos, "erro": erro, "validacao": val,
            "arq_backup": str(bkp), "arq_log": str(arq_log)}


# ================================================================ validação
def validar(antes, final, delta, mapa, feitos):
    probs = []
    lpt = validar_comerciais_locais(antes, final)
    probs += lpt["problemas"]
    tocados = feitos["retirar"] | feitos["atualizar"] | feitos["posicionar"] | feitos["inseridos"]

    def linhas(rot):
        return {i["id"]: (chave_prog(p["nome_programa"]), b["ordem_break"], bool(i.get("retirado")), tuple(campos(i).values()))
                for p in rot["programas"] for b in p["breaks"] for i in b["itens"]}

    la, lf = linhas(antes), linhas(final)
    for iid, v in la.items():
        if iid in tocados:
            continue
        if lf.get(iid) != v:
            probs.append({"erro": "linha fora do plano foi alterada/removida", "id": iid, "cm_id": v[3][0]})
    novos = set(lf) - set(la)
    if novos - feitos["inseridos"]:
        probs.append({"erro": "linhas novas no destino que não estavam no plano", "ids": sorted(novos - feitos["inseridos"])})
    for iid in feitos["retirar"]:
        if iid in lf and not lf[iid][2]:
            probs.append({"erro": "linha do plano não foi retirada", "id": iid})

    # ordem relativa das linhas não movidas, por break
    def seq(rot, ignorar):
        return {(chave_prog(p["nome_programa"]), b["ordem_break"]):
                [i["id"] for i in itens_ordenados(b) if i["id"] not in ignorar and not i.get("retirado")]
                for p in rot["programas"] for b in p["breaks"]}
    ign = feitos["posicionar"] | feitos["inseridos"] | feitos["retirar"]
    sa, sf = seq(antes, ign), seq(final, ign)
    mudou = [list(k) for k in sa if sa[k] != sf.get(k, [])]
    if mudou:
        probs.append({"erro": "ordem das demais linhas mudou", "breaks": mudou[:20]})
    return {"ok": not probs, "lpt_antes": lpt["antes"], "lpt_depois": lpt["depois"], "problemas": probs,
            "inseridos": len(feitos["inseridos"]), "retirados": len(feitos["retirar"]),
            "atualizados": len(feitos["atualizar"]), "movidos": len(feitos["posicionar"])}


# ================================================================ CLI
def imprimir(delta, fb):
    for x in delta["retirar"]:
        print(f"  RETIRAR   {x['antes']['nome']} brk {x['antes']['brk']} {x['antes']['cm_id']}")
    for x in delta["atualizar"]:
        print(f"  ATUALIZAR {x['depois']['nome']} brk {x['depois']['brk']} {x['antes']['cm_id']} {x['dif']}")
    for x in delta["posicionais"]:
        b = x["depois"]
        print(f"  {x['op'].upper():9} {b['nome']} brk {b['brk']} pos {b['pos'] + 1} {b['origem']}/{b['tipo_midia']} {b['cm_id']}")
    for a in delta["avisos"]:
        print(f"  aviso: {a['programa']} brk {a['break']} {a['cm_id']} — {a['motivo']}")


def main():
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--origem", type=int, required=True)
    ap.add_argument("--destino", type=int)
    ap.add_argument("--foto", help="foto anterior da origem (json)")
    ap.add_argument("--salvar-foto", help="salva a foto atual da origem neste arquivo e sai")
    ap.add_argument("--executar", action="store_true")
    a = ap.parse_args()
    s = criar_sessao()
    orig = ler_roteiro(s, a.origem)
    if a.salvar_foto:
        with open(a.salvar_foto, "w", encoding="utf-8") as f:
            json.dump({"foto": foto_serializavel(foto(orig)), "roteiro": orig}, f, ensure_ascii=False)
        print("Foto salva:", a.salvar_foto)
        return
    with open(a.foto, encoding="utf-8") as f:
        salvo = json.load(f)
    fa, fb = foto_de_json(salvo["foto"]), foto(orig)
    dest = ler_roteiro(s, a.destino)
    mapa = montar_mapa(salvo["roteiro"], dest)
    delta = calcular_delta(fa, fb, mapa)
    print(f"Mapa: {len(mapa)} linhas casadas | delta: {len(delta['retirar'])} retirar, {len(delta['atualizar'])} atualizar, "
          f"{len(delta['posicionais'])} mover/inserir, {len(delta['avisos'])} avisos")
    imprimir(delta, fb)
    if not a.executar:
        print("(simulação — use --executar para gravar)")
        return
    res = aplicar_delta(s, a.origem, a.destino, delta, fb, mapa)
    v = res["validacao"]
    print("ERRO:", res["erro"]) if res["erro"] else None
    print(f"Validação {'OK' if v['ok'] else 'FALHOU'} — L/PT {v['lpt_antes']} = {v['lpt_depois']} · inseridos {v['inseridos']} · "
          f"retirados {v['retirados']} · atualizados {v['atualizados']} · movidos {v['movidos']}")
    for p in v["problemas"][:20]:
        print("  -", p)
    print("Log:", res["arq_log"])


if __name__ == "__main__":
    main()
