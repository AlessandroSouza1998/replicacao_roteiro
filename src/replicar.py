"""Card 2 — Replica mídias de um roteiro (origem) para outro (destino).

Fluxo:
  1. ANTES   — conta e registra a posição exata dos comerciais locais (L/PT) do destino.
  2. INSERÇÃO — insere as mídias da origem no destino casando por NOME DO PROGRAMA + BREAK.
  3. DEPOIS  — valida que os comerciais locais do destino não mudaram (quantidade, break, ordem,
               dados e posição) e que cada mídia inserida caiu no programa/break correto.

Regras:
  - Nunca copia itens da origem com origem="L" e tipo_midia="PT".
  - Nunca altera/remove itens do destino: apenas insere.
  - Mídia que já existe no mesmo programa+break do destino (mesmo cm_id) é pulada.
  - Posição dentro do break: ao lado do vizinho correspondente da origem.
  - Programa ou break inexistente no destino, item retirado ou break cancelado: não insere, reporta.

Uso:
  python -m src.replicar --origem 684 --destino 685                      # simulação (não grava)
  python -m src.replicar --origem 684 --destino 685 --executar           # grava (pede confirmação)
  python -m src.replicar --origem 684 --destino 685 --executar --limite 1 --sim
"""
import argparse
import json
import time
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime
from difflib import SequenceMatcher

from src import config
from src.auth import criar_sessao, login
from src.extract import get_json

PASTA = config.RAIZ / "data"
CAMPOS_ITEM = ("origem", "cm_id", "titulo_midia", "tempo", "tipo_midia", "cliente_controlador")
CAMPOS_COMERCIAL = ("origem", "tipo_midia", "ip_pt", "cm_id", "titulo_midia", "tempo", "cliente_controlador", "segmento")


def agora():
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def salvar_json(dados, subpasta, nome):
    pasta = PASTA / subpasta
    pasta.mkdir(parents=True, exist_ok=True)
    arq = pasta / nome
    with open(arq, "w", encoding="utf-8") as f:
        json.dump(dados, f, ensure_ascii=False, indent=2)
    return arq


def ler_roteiro(session, rid):
    return get_json(session, f"{config.BASE_URL}/api/roteiros/{rid}", {})


def eh_local_pt(item):
    return item.get("origem") == "L" and (item.get("tipo_midia") or "").upper() == "PT"


def normalizar(txt):
    return unicodedata.normalize("NFKD", txt or "").encode("ascii", "ignore").decode().strip().upper()


def eh_incluido_manual(item):
    """Item incluído manualmente na plataforma: cliente_controlador = 'INCLUÍDO POR: <usuário>'."""
    return normalizar(item.get("cliente_controlador")).startswith("INCLUIDO POR")


def copiavel(item):
    """Regra de cópia: somente 'INCLUÍDO POR', nunca comercial (tipo PT, qualquer origem), nunca retirado."""
    return eh_incluido_manual(item) and not eh_comercial(item)


# ================================================================ REGRA INVIOLÁVEL — comerciais
# Comercial = toda linha de tipo de mídia PT (L/PT, R/PT, C/PT).
# Comerciais NUNCA são levados para outro roteiro, e NUNCA são alterados, retirados ou
# remanejados no roteiro de destino. Qualquer tentativa é uma VIOLAÇÃO: a operação é bloqueada
# antes de gravar, e a validação pós-gravação confere todos os comerciais do destino.
class ViolacaoComercial(RuntimeError):
    pass


def eh_comercial(item):
    return (item.get("tipo_midia") or "").strip().upper() == "PT"


def proibir_comercial(item, acao):
    """Barreira final antes de qualquer gravação: levanta ViolacaoComercial se `item` for comercial."""
    if item is not None and eh_comercial(item):
        raise ViolacaoComercial(f"VIOLAÇÃO BLOQUEADA — tentativa de {acao} comercial "
                                f"{item.get('origem')}/{item.get('tipo_midia')} {item.get('cm_id')} "
                                f"({item.get('titulo_midia')}). Comerciais nunca podem ser mexidos ou levados a outro roteiro.")


# ================================================================ REGRA DE REPLICAÇÃO (manual e automática) — 2026-12-28
# Leva da origem para o destino SOMENTE: CH e CP (de rede ou local) + PT de REDE (origem R ou C).
# Nunca L/PT (comercial local da praça), nunca outros tipos (VH, CA, FL, FI, OU, CC…).
# A origem (R/C/L) de uma linha já existente no destino nunca é alterada.
# (A Correção de CM ID continua usando eh_comercial/proibir_comercial: nenhum PT.)
TIPOS_LEVAR = ("CH", "CP")
ORIGENS_REDE = ("R", "C")


def valor_cmp(k, v):
    """Valor para comparação: a plataforma grava texto em maiúsculas e sem espaços nas pontas."""
    return str(v).strip().upper() if isinstance(v, str) else v


def tipo(it):
    return (it.get("tipo_midia") or "").strip().upper()


def eh_rede(it):
    return (it.get("origem") or "").strip().upper() in ORIGENS_REDE


def eh_comercial_local(it):
    return it is not None and (it.get("origem") or "").strip().upper() == "L" and tipo(it) == "PT"


def levavel(it):
    """Linha que a replicação leva/espelha: CH ou CP de qualquer origem, ou PT de rede (R/C)."""
    if it is None or it.get("retirado"):
        return False
    return tipo(it) in TIPOS_LEVAR or (tipo(it) == "PT" and eh_rede(it))


def proibir_comercial_local(item, acao):
    if eh_comercial_local(item):
        raise ViolacaoComercial(f"VIOLAÇÃO BLOQUEADA — tentativa de {acao} comercial local L/PT {item.get('cm_id')} "
                                f"({item.get('titulo_midia')}). L/PT nunca pode ser mexido nem levado a outro roteiro.")


def foto_lpt(rot):
    out = {}
    for p in rot["programas"]:
        for br in p["breaks"]:
            n = 0
            for it in itens_ordenados(br):
                if eh_comercial_local(it):
                    n += 1
                    out[it["id"]] = {"prog": chave_prog(p["nome_programa"]), "brk": br["ordem_break"], "ordem": n,
                                     **{k: it.get(k) for k in CAMPOS_COMERCIAL}, "retirado": bool(it.get("retirado"))}
    return out


def validar_comerciais_locais(antes, depois):
    """Todo L/PT do destino: mesmos ids, programa/break, ordem entre L/PT, campos e flag retirado; nenhum novo."""
    a, d = foto_lpt(antes), foto_lpt(depois)
    probs = []
    for cid, x in a.items():
        y = d.get(cid)
        if y is None:
            probs.append({"erro": "VIOLAÇÃO: L/PT removido", "cm_id": x["cm_id"], "programa": x["prog"], "break": x["brk"]})
        elif x != y:
            dif = [k for k in x if x[k] != y.get(k)]
            probs.append({"erro": f"VIOLAÇÃO: L/PT alterado/remanejado {dif}", "cm_id": x["cm_id"],
                          "programa": x["prog"], "break": x["brk"]})
    for cid in set(d) - set(a):
        probs.append({"erro": "VIOLAÇÃO: L/PT novo no destino", "cm_id": d[cid]["cm_id"],
                      "programa": d[cid]["prog"], "break": d[cid]["brk"]})
    return {"ok": not probs, "antes": len(a), "depois": len(d), "problemas": probs}


def foto_comerciais(rot):
    """Todos os comerciais (tipo PT, qualquer origem) com programa, break, ordem entre comerciais e dados."""
    out = {}
    for p in rot["programas"]:
        for br in p["breaks"]:
            n = 0
            for it in itens_ordenados(br):
                if eh_comercial(it):
                    n += 1
                    out[it["id"]] = {"programa": chave_prog(p["nome_programa"]), "break": br["ordem_break"], "ordem": n,
                                     **{k: it.get(k) for k in CAMPOS_COMERCIAL}, "retirado": bool(it.get("retirado"))}
    return out


def validar_comerciais(antes_rot, depois_rot):
    """Compara TODOS os comerciais do roteiro antes × depois. Qualquer diferença é violação."""
    a, d = foto_comerciais(antes_rot), foto_comerciais(depois_rot)
    problemas = []
    for cid, x in a.items():
        y = d.get(cid)
        if y is None:
            problemas.append({"erro": "VIOLAÇÃO: comercial removido", "id": cid, "cm_id": x["cm_id"],
                              "programa": x["programa"], "break": x["break"]})
            continue
        if (x["programa"], x["break"], x["ordem"]) != (y["programa"], y["break"], y["ordem"]):
            problemas.append({"erro": "VIOLAÇÃO: comercial remanejado (programa/break/ordem)", "id": cid, "cm_id": x["cm_id"],
                              "programa": x["programa"], "break": x["break"], "depois": [y["programa"], y["break"], y["ordem"]]})
        dif = [k for k in (*CAMPOS_COMERCIAL, "retirado") if x.get(k) != y.get(k)]
        if dif:
            problemas.append({"erro": f"VIOLAÇÃO: comercial alterado {dif}", "id": cid, "cm_id": x["cm_id"],
                              "programa": x["programa"], "break": x["break"]})
    for cid in set(d) - set(a):
        y = d[cid]
        problemas.append({"erro": "VIOLAÇÃO: comercial novo levado ao roteiro", "id": cid, "cm_id": y["cm_id"],
                          "programa": y["programa"], "break": y["break"]})
    return {"ok": not problemas, "comerciais_antes": len(a), "comerciais_depois": len(d), "problemas": problemas}


def chave_prog(nome):
    return nome.strip().upper()


def breaks_ordenados(prog):
    return sorted(prog["breaks"], key=lambda b: b["ordem_break"])


def itens_ordenados(br):
    return sorted(br["itens"], key=lambda i: i["posicao_item"])


def resumo(it):
    return {k: it.get(k) for k in ("id", "origem", "tipo_midia", "cm_id", "titulo_midia", "tempo")}


# ================================================================ 1. ANTES — comerciais locais do destino
def mapear_comerciais(rot):
    """Todos os comerciais L/PT do roteiro com programa, break e posição exata."""
    out = []
    for p in sorted(rot["programas"], key=lambda p: p["ordem_programa"]):
        for br in breaks_ordenados(p):
            ordem_lpt = 0
            for it in itens_ordenados(br):
                if eh_local_pt(it):
                    ordem_lpt += 1
                    out.append({
                        "id": it["id"],
                        "programa": p["nome_programa"],
                        "ordem_programa": p["ordem_programa"],
                        "break": br["ordem_break"],
                        "posicao_item": it["posicao_item"],
                        "ordem_entre_locais_no_break": ordem_lpt,
                        **{k: it.get(k) for k in CAMPOS_COMERCIAL},
                    })
    return out


def contagem_por_break(comerciais):
    return Counter((c["programa"], c["break"]) for c in comerciais)


def imprimir_contagem(comerciais):
    print(f"\nComerciais locais (L/PT) no destino: {len(comerciais)}")
    por_prog = Counter(c["programa"] for c in comerciais)
    for prog, n in por_prog.items():
        brks = sorted({c["break"] for c in comerciais if c["programa"] == prog})
        print(f"  {prog:<32} {n:>3}  (breaks {brks})")


# ================================================================ 2. PLANO — casando por programa + break
def montar_plano(orig, dest, ja_copiados=frozenset()):
    progs_dest = {chave_prog(p["nome_programa"]): p for p in dest["programas"]}
    insercoes, pulados = [], []

    def pular(prog, brk, motivo, it):
        pulados.append({"programa": prog, "break": brk, "motivo": motivo, **resumo(it)})

    for prog_o in sorted(orig["programas"], key=lambda p: p["ordem_programa"]):
        nome = prog_o["nome_programa"]
        prog_d = progs_dest.get(chave_prog(nome))
        breaks_d = {b["ordem_break"]: b for b in prog_d["breaks"]} if prog_d else {}

        for br_o in breaks_ordenados(prog_o):
            brk = br_o["ordem_break"]
            lo = itens_ordenados(br_o)
            # regra: só 'INCLUÍDO POR' (nunca L/PT) e que ainda não tenham sido copiados antes
            candidatos = [it for it in lo if copiavel(it) and it["id"] not in ja_copiados]
            if prog_d is None:
                for it in candidatos:
                    pular(nome, brk, "programa inexistente no destino", it)
                continue
            br_d = breaks_d.get(brk)
            if br_d is None:
                for it in candidatos:
                    pular(nome, brk, "break inexistente no destino", it)
                continue
            ld = itens_ordenados(br_d)
            if not ld:
                for it in candidatos:
                    pular(nome, brk, "break vazio no destino", it)
                continue

            # alinhamento por cm_id dentro do mesmo programa+break
            sm = SequenceMatcher(a=[x["cm_id"] for x in lo], b=[x["cm_id"] for x in ld], autojunk=False)
            par = {}
            for bl in sm.get_matching_blocks():
                for k in range(bl.size):
                    par[bl.a + k] = bl.b + k
            livres = defaultdict(list)  # mesmo cm_id no break do destino, mas fora de ordem
            usados = set(par.values())
            for j, y in enumerate(ld):
                if j not in usados:
                    livres[y["cm_id"]].append(j)

            ancora = {i: {"tipo": "destino", "item_id": ld[j]["id"]} for i, j in par.items()}
            a_inserir = []
            for i, it in enumerate(lo):
                if i in par or not copiavel(it) or it["id"] in ja_copiados:
                    continue
                if livres.get(it["cm_id"]):
                    livres[it["cm_id"]].pop(0)
                    pular(nome, brk, "já existe no break do destino", it)
                elif it.get("retirado"):
                    pular(nome, brk, "item retirado na origem", it)
                elif br_o["cancelado"]:
                    pular(nome, brk, "break cancelado na origem", it)
                else:
                    a_inserir.append(i)

            ultimo_d = {"tipo": "destino", "item_id": ld[-1]["id"]}
            ultimo_inserido_sem_ref = None
            for i in a_inserir:
                ref, linha = None, None
                for k in range(i - 1, -1, -1):          # vizinho anterior → abaixo dele
                    if k in ancora:
                        ref, linha = ancora[k], "DOWN"
                        break
                if ref is None:
                    for k in range(i + 1, len(lo)):     # vizinho seguinte → acima dele
                        if k in par:
                            ref, linha = ancora[k], "UP"
                            break
                if ref is None:                         # nenhum item em comum: final do break
                    ref, linha = (ultimo_inserido_sem_ref or ultimo_d), "DOWN"
                seq = len(insercoes)
                insercoes.append({
                    "seq": seq, "programa": nome, "break": brk,
                    "ancora": ref, "linha": linha,
                    "item": {k: lo[i].get(k) for k in CAMPOS_ITEM},
                    "item_origem_id": lo[i]["id"],
                })
                ancora[i] = {"tipo": "inserido", "seq": seq}
                if linha == "DOWN" and ref in (ultimo_d, ultimo_inserido_sem_ref):
                    ultimo_inserido_sem_ref = ancora[i]
    return insercoes, pulados


# ================================================================ execução
def localizar(rot, item_id):
    for p in rot["programas"]:
        for br in p["breaks"]:
            for it in br["itens"]:
                if it["id"] == item_id:
                    return p, br, it
    return None


def ids_itens(rot):
    return {it["id"] for p in rot["programas"] for br in p["breaks"] for it in br["itens"]}


def post(session, path, params, body):
    url = config.BASE_URL + path
    r = session.post(url, params=params, json=body, timeout=config.TIMEOUT)
    if r.status_code == 401:
        login(session)
        r = session.post(url, params=params, json=body, timeout=config.TIMEOUT)
    return r


def executar(session, did, insercoes, log, inseridos, progresso=None, guarda=None):
    guarda = guarda or proibir_comercial
    dest = ler_roteiro(session, did)
    for ins in insercoes:
        anc = ins["ancora"]
        anc_id = anc["item_id"] if anc["tipo"] == "destino" else inseridos.get(anc["seq"], {}).get("id")
        loc = localizar(dest, anc_id) if anc_id else None
        if not loc:
            raise RuntimeError(f"seq {ins['seq']}: âncora não encontrada no destino ({anc}).")
        p, br, it_ref = loc
        if chave_prog(p["nome_programa"]) != chave_prog(ins["programa"]) or br["ordem_break"] != ins["break"]:
            raise RuntimeError(f"seq {ins['seq']}: âncora fora do programa/break esperado "
                               f"({p['nome_programa']} brk {br['ordem_break']} ≠ {ins['programa']} brk {ins['break']}).")
        params = {"ordem_programa": p["ordem_programa"], "break_ordem": br["ordem_break"],
                  "posicao_item": it_ref["posicao_item"], "linha": ins["linha"]}
        antes = ids_itens(dest)
        guarda(ins["item"], "levar para o roteiro")
        r = post(session, f"/api/roteiros/{did}/itens/{anc_id}/criar", params, ins["item"])
        reg = {"seq": ins["seq"], "programa": ins["programa"], "break": ins["break"],
               "cm_id": ins["item"]["cm_id"], "params": params, "http": r.status_code}
        try:
            reg["resposta"] = r.json()
        except ValueError:
            reg["resposta"] = r.text[:500]
        log.append(reg)
        if not r.ok:
            raise RuntimeError(f"seq {ins['seq']}: HTTP {r.status_code} — {reg['resposta']}")

        dest = ler_roteiro(session, did)
        novos = ids_itens(dest) - antes
        if len(novos) != 1:
            raise RuntimeError(f"seq {ins['seq']}: esperado 1 item novo no destino, encontrados {len(novos)}.")
        novo_id = novos.pop()
        p2, br2, novo = localizar(dest, novo_id)
        inseridos[ins["seq"]] = {"id": novo_id, "programa": ins["programa"], "break": ins["break"],
                                 "cm_id": ins["item"]["cm_id"]}
        reg["novo_item_id"] = novo_id
        reg["posicao"] = novo["posicao_item"]
        print(f"  [{ins['seq'] + 1}/{len(insercoes)}] {ins['programa']} brk {ins['break']} | "
              f"{ins['item']['origem']}/{ins['item']['tipo_midia']} {ins['item']['cm_id']} -> posição {novo['posicao_item']}")
        if progresso:
            progresso(len(inseridos), len(insercoes), reg)
        if chave_prog(p2["nome_programa"]) != chave_prog(ins["programa"]) or br2["ordem_break"] != ins["break"]:
            raise RuntimeError(f"seq {ins['seq']}: item inserido em local errado "
                               f"({p2['nome_programa']} brk {br2['ordem_break']}).")
        time.sleep(0.3)
    return dest


# ================================================================ 3. DEPOIS — validação
def simular_resultado(backup, insercoes, inseridos):
    """Aplica localmente as inserções realizadas sobre o backup → roteiro ESPERADO.
    Os itens simulados recebem o id real (de `inseridos`) para comparação direta."""
    r = json.loads(json.dumps(backup))
    for ins in insercoes:
        if ins["seq"] not in inseridos:
            continue
        anc = ins["ancora"]
        anc_id = anc["item_id"] if anc["tipo"] == "destino" else inseridos[anc["seq"]]["id"]
        loc = localizar(r, anc_id)
        if not loc:
            continue
        _, br, _ = loc
        its = itens_ordenados(br)
        k = next(n for n, it in enumerate(its) if it["id"] == anc_id)
        its.insert(k if ins["linha"] == "UP" else k + 1, {**ins["item"], "id": inseridos[ins["seq"]]["id"]})
        for n, it in enumerate(its, 1):
            it["posicao_item"] = n
        br["itens"] = its
    return r


def posicoes(rot):
    return {it["id"]: (chave_prog(p["nome_programa"]), br["ordem_break"], it["posicao_item"])
            for p in rot["programas"] for br in p["breaks"] for it in br["itens"]}


def validar(backup, final, inseridos, insercoes):
    antes = {c["id"]: c for c in mapear_comerciais(backup)}
    depois = {c["id"]: c for c in mapear_comerciais(final)}
    ids_novos = {v["id"] for v in inseridos.values()}
    pos_esperada = posicoes(simular_resultado(backup, insercoes, inseridos))
    pos_atual = posicoes(final)

    problemas = []
    for cid, a in antes.items():
        d = depois.get(cid)
        if d is None:
            problemas.append({"id": cid, "cm_id": a["cm_id"], "programa": a["programa"], "break": a["break"],
                              "erro": "comercial removido"})
            continue
        if (chave_prog(d["programa"]), d["break"]) != (chave_prog(a["programa"]), a["break"]):
            problemas.append({"id": cid, "cm_id": a["cm_id"], "erro": "mudou de programa/break",
                              "antes": [a["programa"], a["break"]], "depois": [d["programa"], d["break"]]})
            continue
        dif = [k for k in CAMPOS_COMERCIAL if a.get(k) != d.get(k)]
        if dif:
            problemas.append({"id": cid, "cm_id": a["cm_id"], "erro": f"dados alterados: {dif}"})
        if a["ordem_entre_locais_no_break"] != d["ordem_entre_locais_no_break"]:
            problemas.append({"id": cid, "cm_id": a["cm_id"], "erro": "ordem entre os comerciais do break mudou"})
        if pos_atual.get(cid) != pos_esperada.get(cid):
            problemas.append({"id": cid, "cm_id": a["cm_id"], "programa": a["programa"], "break": a["break"],
                              "erro": "comercial em posição inesperada", "posicao_antes": a["posicao_item"],
                              "posicao_esperada": pos_esperada.get(cid, [None])[-1],
                              "posicao_atual": d["posicao_item"]})
    for cid in set(depois) - set(antes):
        if cid not in ids_novos:
            d = depois[cid]
            problemas.append({"id": cid, "cm_id": d["cm_id"], "programa": d["programa"], "break": d["break"],
                              "erro": "comercial L/PT novo que não existia antes"})

    # mídias inseridas: conferir programa/break
    for v in inseridos.values():
        loc = localizar(final, v["id"])
        if not loc:
            problemas.append({"id": v["id"], "cm_id": v["cm_id"], "erro": "mídia inserida não encontrada"})
        elif (chave_prog(loc[0]["nome_programa"]), loc[1]["ordem_break"]) != (chave_prog(v["programa"]), v["break"]):
            problemas.append({"id": v["id"], "cm_id": v["cm_id"], "erro": "mídia inserida em programa/break errado",
                              "esperado": [v["programa"], v["break"]],
                              "atual": [loc[0]["nome_programa"], loc[1]["ordem_break"]]})
        elif pos_atual.get(v["id"]) != pos_esperada.get(v["id"]):
            problemas.append({"id": v["id"], "cm_id": v["cm_id"], "programa": v["programa"], "break": v["break"],
                              "erro": "mídia inserida em posição inesperada",
                              "posicao_esperada": pos_esperada.get(v["id"], [None])[-1],
                              "posicao_atual": pos_atual[v["id"]][-1]})

    # demais itens originais do destino (Rede, Cobrir, outros Locais) também não podem se mover
    for iid, pos in posicoes(backup).items():
        if iid not in antes and pos_atual.get(iid) != pos_esperada.get(iid):
            problemas.append({"id": iid, "erro": "item original do destino em posição inesperada",
                              "esperado": pos_esperada.get(iid), "atual": pos_atual.get(iid)})

    total_antes, total_depois = len(ids_itens(backup)), len(ids_itens(final))
    if total_depois != total_antes + len(inseridos):
        problemas.append({"erro": "total de itens do roteiro inconsistente", "antes": total_antes,
                          "inseridos": len(inseridos), "depois": total_depois})

    cont_a, cont_d = contagem_por_break(antes.values()), contagem_por_break(depois.values())
    return {
        "ok": not problemas,
        "comerciais_locais_antes": len(antes),
        "comerciais_locais_depois": len(depois),
        "contagem_por_break_igual": cont_a == cont_d,
        "midias_inseridas": len(inseridos),
        "itens_roteiro_antes": total_antes,
        "itens_roteiro_depois": total_depois,
        "problemas": problemas,
    }


# ================================================================ mapa de cópias (origem → destino)
def arq_mapa(origem, destino):
    return PASTA / "mapas" / f"mapa_{origem}_{destino}.json"


def carregar_mapa(origem, destino):
    """{id_item_origem: {destino_item_id, cm_id, programa, break, copiado_em, retirado_em}}"""
    arq = arq_mapa(origem, destino)
    if not arq.exists():
        return {}
    with open(arq, encoding="utf-8") as f:
        return json.load(f)


def salvar_mapa(origem, destino, mapa):
    salvar_json(mapa, "mapas", f"mapa_{origem}_{destino}.json")


# ================================================================ retiradas espelhadas
def planejar_retiradas(orig, dest, mapa):
    """Itens copiados pelo script cujo original foi retirado/removido na origem, ou MOVIDO para outro
    programa/break na origem (a cópia sai do break antigo e é reinserida no novo pelo plano de inserções)."""
    orig_itens = {it["id"]: it for p in orig["programas"] for br in p["breaks"] for it in br["itens"]}
    orig_onde = {it["id"]: (chave_prog(p["nome_programa"]), br["ordem_break"])
                 for p in orig["programas"] for br in p["breaks"] for it in br["itens"]}
    plano = []
    for oid, m in mapa.items():
        if m.get("retirado_em"):
            continue
        o = orig_itens.get(oid)
        loc = localizar(dest, m["destino_item_id"])
        if not loc:
            continue
        p, br, it = loc
        if it.get("retirado") or eh_local_pt(it):
            continue
        movido = False
        if o is not None and not o.get("retirado"):
            if orig_onde[oid] == (chave_prog(p["nome_programa"]), br["ordem_break"]):
                continue                     # continua no mesmo programa/break: nada a fazer
            movido = True
        plano.append({"origem_item_id": oid, "destino_item_id": it["id"], "cm_id": it["cm_id"],
                      "titulo_midia": it["titulo_midia"], "programa": p["nome_programa"], "break": br["ordem_break"],
                      "movido": movido,
                      "motivo_origem": ("movido na origem para " + f"{orig_onde[oid][0]} brk {orig_onde[oid][1]}") if movido
                      else ("retirado na origem" if o is not None else "removido da origem")})
    return plano


def retirar_item(session, did, item_id, motivo, roteiro_atual, guarda=None):
    """Retira uma linha. `roteiro_atual` (leitura recente do destino) é obrigatório: a linha é conferida
    antes de gravar e, se for comercial (tipo PT) ou não existir, a retirada é BLOQUEADA."""
    loc = localizar(roteiro_atual, item_id)
    if not loc:
        raise ViolacaoComercial(f"Retirada bloqueada: linha {item_id} não encontrada no roteiro {did} (não é possível conferir).")
    (guarda or proibir_comercial)(loc[2], "retirar")
    url = f"{config.BASE_URL}/api/roteiros/{did}/itens/{item_id}/retirado"
    r = session.patch(url, params={"motivo_retirada": motivo}, timeout=config.TIMEOUT)
    if r.status_code == 401:
        login(session)
        r = session.patch(url, params={"motivo_retirada": motivo}, timeout=config.TIMEOUT)
    return r


def validar_locais(antes_rot, depois_rot, retirados_ids=()):
    """Validação após retiradas: comerciais locais idênticos (ids, programa/break, dados, ordem)
    e somente os itens previstos foram marcados como retirados."""
    antes = {c["id"]: c for c in mapear_comerciais(antes_rot)}
    depois = {c["id"]: c for c in mapear_comerciais(depois_rot)}
    problemas = []
    for cid, a in antes.items():
        d = depois.get(cid)
        if d is None:
            problemas.append({"id": cid, "cm_id": a["cm_id"], "erro": "comercial removido"})
            continue
        if (a["programa"], a["break"], a["ordem_entre_locais_no_break"]) != (d["programa"], d["break"], d["ordem_entre_locais_no_break"]):
            problemas.append({"id": cid, "cm_id": a["cm_id"], "erro": "comercial mudou de break/ordem"})
        dif = [k for k in CAMPOS_COMERCIAL if a.get(k) != d.get(k)]
        if dif:
            problemas.append({"id": cid, "cm_id": a["cm_id"], "erro": f"dados alterados: {dif}"})
    if set(depois) - set(antes):
        problemas.append({"erro": "comercial L/PT novo que não existia antes", "ids": sorted(set(depois) - set(antes))})
    # na plataforma, "retirar" pode marcar o item (retirado=True) ou removê-lo do roteiro: ambos contam
    ids_a, ids_d = ids_itens(antes_rot), ids_itens(depois_rot)
    ret_a = {it["id"] for p in antes_rot["programas"] for br in p["breaks"] for it in br["itens"] if it.get("retirado")}
    ret_d = {it["id"] for p in depois_rot["programas"] for br in p["breaks"] for it in br["itens"] if it.get("retirado")}
    saiu = (ret_d - ret_a) | (ids_a - ids_d)
    inesperados = sorted(saiu - set(retirados_ids))
    nao_retirados = sorted(set(retirados_ids) - saiu)
    if inesperados:
        problemas.append({"erro": "itens retirados/removidos sem estar no plano", "ids": inesperados})
    if nao_retirados:
        problemas.append({"erro": "itens do plano que não foram retirados", "ids": nao_retirados})
    # demais itens não podem mudar de programa/break nem de ordem relativa
    def seq(rot, ignorar):
        return {(p["nome_programa"], br["ordem_break"]): [i["id"] for i in itens_ordenados(br) if i["id"] not in ignorar]
                for p in rot["programas"] for br in p["breaks"]}
    ignorar = saiu | (ids_d - ids_a)
    sa, sd = seq(antes_rot, ignorar), seq(depois_rot, ignorar)
    mudou = [k for k in sa if sa[k] != sd.get(k, [])]
    if mudou:
        problemas.append({"erro": "ordem dos demais itens mudou", "breaks": [list(k) for k in mudou][:20]})
    return {"ok": not problemas, "comerciais_locais_antes": len(antes), "comerciais_locais_depois": len(depois),
            "retirados": len(set(retirados_ids) & saiu), "problemas": problemas}


def aplicar_retiradas(session, origem, destino, retiradas, mapa, progresso=None, motivo=None):
    antes = ler_roteiro(session, destino)
    log, feitos, erro = [], [], None
    motivo = motivo or f"Retirado na origem (roteiro #{origem}) - replicador"
    for n, r in enumerate(retiradas, 1):
        resp = retirar_item(session, destino, r["destino_item_id"], motivo, antes)
        reg = {**r, "http": resp.status_code}
        log.append(reg)
        if not resp.ok:
            erro = f"retirada {r['cm_id']}: HTTP {resp.status_code} — {resp.text[:300]}"
            break
        feitos.append(r["destino_item_id"])
        oid = r.get("origem_item_id")
        if mapa is not None and oid in mapa:
            if r.get("movido"):
                # se a cópia já foi reinserida no break novo, o mapa aponta para ela; senão, libera para nova cópia
                if mapa[oid]["destino_item_id"] == r["destino_item_id"]:
                    del mapa[oid]
            else:
                mapa[oid]["retirado_em"] = agora()
        if progresso:
            progresso(n, len(retiradas), reg)
        time.sleep(0.3)
    depois = ler_roteiro(session, destino)
    val = validar_locais(antes, depois, feitos)
    return {"erro": erro, "validacao": val, "registros": log}


# ================================================================ ajuste de tempo local por break
# Regra: o total_local de cada break do destino deve ser igual ao do mesmo break (programa + break) da origem.
# Se o destino estiver acima, retira linhas L/CP (nunca L/PT, nunca itens copiados pelo replicador,
# nunca 'INCLUÍDO POR'), escolhendo a combinação que deixa o destino <= origem o mais perto possível.
# Prioridade: CPs cujo CM não existe no break da origem; depois menos linhas; depois os do fim do break.
# Se o destino estiver abaixo, ou não houver CP suficiente, apenas alerta.
MAX_COMBINACAO = 18


def tempo_local(itens):
    """total_local = soma dos tempos dos itens de origem L (Rede e Cobrir contam como rede)."""
    return sum(int(i.get("tempo") or 0) for i in itens if i.get("origem") == "L" and not i.get("retirado"))


def breaks_por_chave(rot):
    return {(chave_prog(p["nome_programa"]), b["ordem_break"]): (p, b) for p in rot["programas"] for b in p["breaks"]}


def escolher_cps(cands, excesso):
    """Menor combinação com soma >= excesso. Critério: (sobra, nº de linhas, nº que existem na origem, posição)."""
    if not cands or sum(c["tempo"] for c in cands) < excesso:
        return None
    melhor, chave_melhor = None, None
    n = len(cands)
    if n <= MAX_COMBINACAO:
        for mask in range(1, 1 << n):
            sel = [cands[k] for k in range(n) if mask >> k & 1]
            soma = sum(c["tempo"] for c in sel)
            if soma < excesso:
                continue
            chave = (soma - excesso, len(sel), sum(c["existe_na_origem"] for c in sel), -sum(c["posicao_item"] for c in sel))
            if chave_melhor is None or chave < chave_melhor:
                melhor, chave_melhor = sel, chave
    else:  # muitos CPs: guloso pela prioridade
        ordem = sorted(cands, key=lambda c: (c["existe_na_origem"], -c["tempo"], -c["posicao_item"]))
        melhor, soma = [], 0
        for c in ordem:
            if soma >= excesso:
                break
            melhor.append(c)
            soma += c["tempo"]
    return sorted(melhor, key=lambda c: c["posicao_item"])


def planejar_ajuste(orig, dest, insercoes=(), retiradas=(), protegidos=frozenset()):
    """Compara o tempo local de cada break (previsto após inserções/retiradas) e planeja retiradas de L/CP."""
    bo, bd = breaks_por_chave(orig), breaks_por_chave(dest)
    delta = defaultdict(int)
    for ins in insercoes:
        if ins["item"].get("origem") == "L":
            delta[(chave_prog(ins["programa"]), ins["break"])] += int(ins["item"].get("tempo") or 0)
    ret_ids = {r["destino_item_id"] for r in retiradas}
    for r in retiradas:
        loc = localizar(dest, r["destino_item_id"])
        if loc and loc[2].get("origem") == "L":
            delta[(chave_prog(loc[0]["nome_programa"]), loc[1]["ordem_break"])] -= int(loc[2].get("tempo") or 0)

    breaks = []
    for k, (pd, b) in bd.items():
        if k not in bo:
            continue
        po, b_o = bo[k]
        alvo = tempo_local(b_o["itens"])
        atual = tempo_local(b["itens"])
        previsto = atual + delta[k]
        linha = {"programa": pd["nome_programa"], "break": b["ordem_break"], "origem_s": alvo,
                 "destino_s": atual, "previsto_s": previsto, "retirar": [], "final_s": previsto}
        if previsto == alvo:
            linha["status"] = "igual"
        elif previsto < alvo:
            linha["status"] = "abaixo"          # não dá para acrescentar: apenas alerta
        else:
            cms_origem = {i["cm_id"] for i in b_o["itens"] if not i.get("retirado")}
            def elegiveis(tipo, so_ausentes):
                return [{"destino_item_id": i["id"], "cm_id": i["cm_id"], "titulo_midia": i["titulo_midia"],
                         "tipo_midia": tipo, "tempo": int(i.get("tempo") or 0), "posicao_item": i["posicao_item"],
                         "existe_na_origem": i["cm_id"] in cms_origem,
                         "programa": pd["nome_programa"], "break": b["ordem_break"]}
                        for i in b["itens"]
                        if i.get("origem") == "L" and (i.get("tipo_midia") or "").upper() == tipo
                        and not i.get("retirado") and i["id"] not in protegidos and i["id"] not in ret_ids
                        and not eh_incluido_manual(i) and not (so_ausentes and i["cm_id"] in cms_origem)]

            excesso = previsto - alvo
            cands = elegiveis("CP", False)                 # 1º: L/CP
            sel = escolher_cps(cands, excesso)
            if sel is None:
                # CP insuficiente: retira todos os L/CP e, para o restante, L/CH que NÃO existe na origem
                resto = excesso - sum(c["tempo"] for c in cands)
                chs = elegiveis("CH", True)
                sel_ch = escolher_cps(chs, resto)
                parcial = sel_ch is None
                sel = sorted(cands + (chs if parcial else sel_ch), key=lambda c: c["posicao_item"])
                if not sel:
                    linha["status"] = "sem CP/CH suficiente"
                else:
                    linha["retirar"] = sel
                    linha["final_s"] = previsto - sum(c["tempo"] for c in sel)
                    linha["status"] = ("parcial (CP/CH insuficiente)" if linha["final_s"] > alvo else
                                       "ajustado c/ CH (igual)" if linha["final_s"] == alvo else "ajustado c/ CH (abaixo)")
            else:
                linha["retirar"] = sel
                linha["final_s"] = previsto - sum(c["tempo"] for c in sel)
                linha["status"] = "ajustado (igual)" if linha["final_s"] == alvo else "ajustado (abaixo)"
        breaks.append(linha)
    return breaks


def resumo_ajuste(ajuste):
    return {"breaks": len(ajuste),
            "iguais": sum(1 for a in ajuste if a["status"] == "igual"),
            "a_ajustar": sum(1 for a in ajuste if a["retirar"]),
            "linhas_retirar": sum(len(a["retirar"]) for a in ajuste),
            "segundos_retirar": sum(c["tempo"] for a in ajuste for c in a["retirar"]),
            "abaixo": sum(1 for a in ajuste if a["status"] == "abaixo"),
            "sem_cp": sum(1 for a in ajuste if a["status"] in ("sem CP/CH suficiente", "parcial (CP/CH insuficiente)"))}


def validar_tempos(orig, final, ajuste_exec):
    """Após o ajuste: cada break ajustado tem o tempo final previsto e nenhum break ficou acima da origem
    quando havia CP disponível para corrigir."""
    bo, bd = breaks_por_chave(orig), breaks_por_chave(final)
    problemas = []
    for a in ajuste_exec:
        k = (chave_prog(a["programa"]), a["break"])
        if k not in bd:
            problemas.append({"erro": "break não encontrado após ajuste", "programa": a["programa"], "break": a["break"]})
            continue
        real = tempo_local(bd[k][1]["itens"])
        if a["retirar"] and real != a["final_s"]:
            problemas.append({"erro": "tempo local final diferente do previsto", "programa": a["programa"],
                              "break": a["break"], "previsto_s": a["final_s"], "real_s": real})
        api = bd[k][1].get("total_local")
        if api is not None and api != real:
            problemas.append({"erro": "total_local da plataforma diferente da soma dos itens", "programa": a["programa"],
                              "break": a["break"], "total_local": api, "soma": real})
    return problemas


def aplicar_ajuste(session, origem_id, destino_id, protegidos, progresso=None):
    """Recalcula o ajuste sobre o estado REAL do destino (após inserções) e retira os L/CP escolhidos."""
    orig, antes = ler_roteiro(session, origem_id), ler_roteiro(session, destino_id)
    ajuste = planejar_ajuste(orig, antes, protegidos=protegidos)
    alvo = [c for a in ajuste for c in a["retirar"]]
    log, feitos, erro = [], [], None
    motivo = f"Ajuste de tempo local igual à origem (roteiro #{origem_id}) - replicador"
    for n, c in enumerate(alvo, 1):
        resp = retirar_item(session, destino_id, c["destino_item_id"], motivo, antes)
        reg = {**c, "http": resp.status_code}
        log.append(reg)
        if not resp.ok:
            erro = f"ajuste {c['cm_id']}: HTTP {resp.status_code} — {resp.text[:300]}"
            break
        feitos.append(c["destino_item_id"])
        if progresso:
            progresso(n, len(alvo), reg)
        time.sleep(0.3)
    final = ler_roteiro(session, destino_id) if alvo else antes
    val = validar_locais(antes, final, feitos)
    if not erro:
        val["problemas"] += validar_tempos(orig, final, ajuste)
        val["ok"] = not val["problemas"]
    return {"erro": erro, "validacao": val, "registros": log, "ajuste": ajuste, "resumo": resumo_ajuste(ajuste)}


# ================================================================ orquestração (CLI, web e monitor)
def preparar(session, origem, destino, salvar=True):
    """Etapas 1 e 2: lê os roteiros, registra os comerciais locais do destino e monta o plano."""
    if origem == destino:
        raise ValueError("Origem e destino não podem ser o mesmo roteiro.")
    orig, dest = ler_roteiro(session, origem), ler_roteiro(session, destino)
    ts = agora()
    comerciais = mapear_comerciais(dest)
    por_break = [{"programa": p, "break": b, "qtd": n} for (p, b), n in contagem_por_break(comerciais).items()]
    mapa = carregar_mapa(origem, destino)
    retiradas = planejar_retiradas(orig, dest, mapa)
    movidos = {r["origem_item_id"] for r in retiradas if r.get("movido")}
    insercoes, pulados = montar_plano(orig, dest, frozenset(set(mapa) - movidos))  # movidos: reinserir no break novo
    incluidos = sum(1 for p in orig["programas"] for br in p["breaks"] for it in br["itens"] if eh_incluido_manual(it))
    protegidos = frozenset(m["destino_item_id"] for m in mapa.values())
    ajuste = planejar_ajuste(orig, dest, insercoes, retiradas, protegidos)
    arq_cont = arq_plano = None
    linhas_ajuste = sum(len(a["retirar"]) for a in ajuste)
    if salvar or insercoes or retiradas or linhas_ajuste:
        arq_cont = salvar_json({"roteiro": destino, "gerado_em": ts, "total": len(comerciais),
                                "por_programa_break": por_break, "comerciais": comerciais},
                               "contagens", f"locais_pt_{destino}_antes_{ts}.json")
        arq_plano = salvar_json({"origem": origem, "destino": destino, "gerado_em": ts,
                                 "regra": "somente cliente_controlador 'INCLUÍDO POR' (exceto L/PT)",
                                 "total_insercoes": len(insercoes), "total_pulados": len(pulados),
                                 "insercoes": insercoes, "pulados": pulados, "retiradas": retiradas,
                                 "ajuste_tempo": ajuste},
                                "planos", f"plano_{origem}_{destino}_{ts}.json")
    return {"ts": ts, "orig": orig, "dest": dest, "comerciais": comerciais, "por_break": por_break,
            "insercoes": insercoes, "pulados": pulados, "retiradas": retiradas,
            "ajuste": ajuste, "ajuste_resumo": resumo_ajuste(ajuste), "linhas_ajuste": linhas_ajuste,
            "incluidos_origem": incluidos, "ja_copiados": len(mapa),
            "motivos": dict(Counter(p["motivo"] for p in pulados)),
            "arq_contagem": str(arq_cont), "arq_plano": str(arq_plano)}


def aplicar(session, prep, limite=None, progresso=None, com_retiradas=True, com_ajuste=True):
    """Execução e validação: inserções (validação completa) e depois retiradas espelhadas (validação dos locais)."""
    origem, destino, ts, dest = prep["orig"]["id"], prep["dest"]["id"], prep["ts"], prep["dest"]
    alvo = prep["insercoes"][:limite] if limite else prep["insercoes"]
    bkp = salvar_json(dest, "backup", f"roteiro_{destino}_{ts}.json")
    mapa = carregar_mapa(origem, destino)
    log, inseridos, erro = [], {}, None
    if alvo:
        try:
            final = executar(session, destino, alvo, log, inseridos, progresso)
        except Exception as e:
            erro = str(e)
            final = ler_roteiro(session, destino)
    else:
        final = ler_roteiro(session, destino)
    por_seq = {i["seq"]: i for i in alvo}
    for seq, v in inseridos.items():  # registra no mapa tudo que foi realmente inserido
        ins = por_seq[seq]
        mapa[ins["item_origem_id"]] = {"destino_item_id": v["id"], "cm_id": v["cm_id"], "programa": v["programa"],
                                       "break": v["break"], "copiado_em": ts, "retirado_em": None}
    salvar_mapa(origem, destino, mapa)
    val = validar(dest, final, inseridos, alvo)

    ret = None
    if com_retiradas and prep.get("retiradas") and val["ok"] and not erro:
        ret = aplicar_retiradas(session, origem, destino, prep["retiradas"], mapa)
        salvar_mapa(origem, destino, mapa)
        if ret["erro"]:
            erro = ret["erro"]
        if not ret["validacao"]["ok"]:
            val = {**val, "ok": False, "problemas": val["problemas"] + ret["validacao"]["problemas"]}

    aj = None
    if com_ajuste and val["ok"] and not erro:
        protegidos = frozenset(m["destino_item_id"] for m in mapa.values())
        aj = aplicar_ajuste(session, origem, destino, protegidos)
        if aj["erro"]:
            erro = aj["erro"]
        if not aj["validacao"]["ok"]:
            val = {**val, "ok": False, "problemas": val["problemas"] + aj["validacao"]["problemas"]}
        if aj["registros"]:  # comerciais locais finais (após o ajuste)
            val = {**val, "comerciais_locais_depois": aj["validacao"]["comerciais_locais_depois"]}

    arq_log = salvar_json({"erro": erro, "validacao": val, "registros": log, "retiradas": ret, "ajuste_tempo": aj}, "logs",
                          f"execucao_{origem}_{destino}_{ts}.json")
    return {"erro": erro, "validacao": val, "registros": log, "total_alvo": len(alvo),
            "retiradas": ret, "ajuste": aj, "arq_backup": str(bkp), "arq_log": str(arq_log)}


# ================================================================ main (linha de comando)
def main():
    ap = argparse.ArgumentParser(description="Replica mídias de um roteiro para outro (sem copiar Locais PT).")
    ap.add_argument("--origem", type=int, required=True)
    ap.add_argument("--destino", type=int, required=True)
    ap.add_argument("--executar", action="store_true", help="Grava no destino (padrão: só simula)")
    ap.add_argument("--limite", type=int, default=None, help="Executa só as N primeiras inserções")
    ap.add_argument("--sim", action="store_true", help="Não pede confirmação no terminal")
    args = ap.parse_args()

    session = criar_sessao()
    try:
        prep = preparar(session, args.origem, args.destino)
    except ValueError as e:
        raise SystemExit(str(e))
    o, d = prep["orig"], prep["dest"]
    print(f"Origem  {o['id']}: {o['nome_praca']} {o['data']}")
    print(f"Destino {d['id']}: {d['nome_praca']} {d['data']}")
    imprimir_contagem(prep["comerciais"])
    print(f"Contagem/posições salvas: {prep['arq_contagem']}")
    print(f"\nPlano: {len(prep['insercoes'])} inserções | {len(prep['pulados'])} pulados -> {prep['arq_plano']}")
    for m, n in prep["motivos"].items():
        print(f"  pulados - {m}: {n}")
    r = prep["ajuste_resumo"]
    print(f"\nTempo local por break: {r['iguais']}/{r['breaks']} iguais à origem | a ajustar: {r['a_ajustar']} break(s), "
          f"{r['linhas_retirar']} L/CP ({r['segundos_retirar']}s) | abaixo: {r['abaixo']} | sem CP suficiente: {r['sem_cp']}")
    for a in prep["ajuste"]:
        if a["status"] != "igual":
            cps = ", ".join(f"{c['cm_id']}({c['tempo']}s)" for c in a["retirar"])
            print(f"  {a['programa'][:26]:26} brk {a['break']}: origem {a['origem_s']}s | destino {a['destino_s']}s "
                  f"-> previsto {a['previsto_s']}s -> final {a['final_s']}s | {a['status']}{' | retirar: ' + cps if cps else ''}")

    if not args.executar:
        print("\nSIMULAÇÃO: nada foi gravado. Use --executar para aplicar.")
        return
    total = len(prep["insercoes"][: args.limite] if args.limite else prep["insercoes"])
    if not total and not prep["retiradas"] and not prep["linhas_ajuste"]:
        print("Nada a fazer.")
        return
    if not args.sim:
        resp = input(f"Inserir {total} mídias no roteiro {d['id']}? Digite SIM para confirmar: ")
        if resp.strip().upper() != "SIM":
            raise SystemExit("Cancelado.")

    res = aplicar(session, prep, args.limite)
    val = res["validacao"]
    print(f"\nBackup do destino: {res['arq_backup']}")
    if res["erro"]:
        print(f"ERRO: {res['erro']}")
    print(f"\nMídias inseridas: {val['midias_inseridas']}/{res['total_alvo']}")
    print(f"Comerciais locais: {val['comerciais_locais_antes']} antes / {val['comerciais_locais_depois']} depois "
          f"| contagem por break igual: {'SIM' if val['contagem_por_break_igual'] else 'NÃO'}")
    if val["ok"]:
        print("VALIDAÇÃO OK — nenhum comercial local foi alterado, removido ou deslocado indevidamente.")
    else:
        print(f"VALIDAÇÃO FALHOU — {len(val['problemas'])} problema(s):")
        for pr in val["problemas"][:20]:
            print("  -", pr)
    print(f"Log: {res['arq_log']}")


if __name__ == "__main__":
    main()
