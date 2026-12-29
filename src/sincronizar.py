"""Sincronização por break: deixa o destino IDÊNTICO à origem nas linhas-alvo.

Linhas-alvo (origem e destino), regra de 2026-12-28: CH e CP de qualquer origem + PT de REDE (origem R/C).
A origem (R/C/L) de uma linha do destino nunca é alterada.
REGRA INVIOLÁVEL: comercial local (L/PT) NUNCA é levado para outro roteiro e NUNCA é alterado, retirado ou
remanejado no destino. Isso é garantido em 4 camadas:
  1. seleção (alvo exclui L/PT)  2. conferência do plano contra a leitura atual do destino antes de gravar
  3. barreira em cada gravação (proibir_comercial_local)  4. validação de TODOS os L/PT após gravar.
Qualquer tentativa é tratada como VIOLAÇÃO: nada é gravado e a execução falha.

Para cada programa + break (o IP/PT é do break: break 0 = IP, demais = PT):
  - mesmo CM nas duas pontas      → ATUALIZAR se título/tempo/tipo/origem/cliente diferem
  - CM diferente no mesmo lugar   → ATUALIZAR a linha do destino com o material da origem (troca no lugar)
  - só na origem                  → INSERIR ao lado do mesmo vizinho
  - só no destino                 → RETIRAR
A API não tem PUT/DELETE: ATUALIZAR = PATCH .../atualizar · RETIRAR = PATCH .../retirado · INSERIR = POST .../criar.

Uso:
    python -m src.sincronizar --origem 684 --destino 685             # simulação
    python -m src.sincronizar --origem 684 --destino 685 --executar  # grava (backup + validação)
"""
import argparse
import time
from collections import Counter
from difflib import SequenceMatcher

from src import config
from src.auth import criar_sessao, login
from src.replicar import (CAMPOS_ITEM, ViolacaoComercial, agora, levavel, proibir_comercial_local, validar_comerciais_locais,
                          breaks_por_chave, carregar_mapa, chave_prog, eh_rede, tipo, valor_cmp,
                          executar, ids_itens, itens_ordenados, ler_roteiro, localizar, mapear_comerciais,
                          retirar_item, salvar_json, salvar_mapa, validar_locais)

CAMPOS_SYNC = ("cm_id", "titulo_midia", "tempo", "tipo_midia", "origem", "cliente_controlador")
CAMPOS_COMPARA = ("cm_id", "titulo_midia", "tempo", "tipo_midia")   # origem nunca é alterada; cliente/controlador é carimbado pela plataforma
REGRA = "CH e CP (rede ou local) + PT de rede; nunca L/PT; origem das linhas nunca alterada; destino idêntico à origem por break"


# ================================================================ regras
def alvo(it):
    return levavel(it)


def pode_parear(o, d):
    """A linha d do destino só recebe o material de o se forem da mesma classe: rede (R/C) com rede, local (L) com
    local. Assim a origem nunca muda de sentido e nunca surge L/PT (a origem de d é mantida)."""
    return eh_rede(o) == eh_rede(d) and not ((d.get("origem") or "").strip().upper() == "L" and tipo(o) == "PT")


def campos(it):
    return {k: it.get(k) for k in CAMPOS_SYNC}


def assinatura_linha(it):
    return tuple(valor_cmp(k, it.get(k)) for k in CAMPOS_COMPARA)


def ip_pt_break(br):
    return next((i.get("ip_pt") for i in br["itens"] if i.get("ip_pt")), None)


def vivos(br):
    return [i for i in itens_ordenados(br) if not i.get("retirado")]


# ================================================================ planejamento
def planejar_break(nome, brk, br_o, br_d, seq0):
    """Retorna (atualizar, inserir, retirar, pulados) para um break."""
    lo_all, ld_all = vivos(br_o), vivos(br_d)
    lo = [i for i in lo_all if alvo(i)]
    ld = [i for i in ld_all if alvo(i)]
    atual, ins, ret, pul = [], [], [], []
    par = {}                       # id origem (alvo) -> item destino
    a_inserir = []                 # itens origem (alvo) a inserir
    sm = SequenceMatcher(a=[x["cm_id"] for x in lo], b=[x["cm_id"] for x in ld], autojunk=False)
    for op, a1, a2, b1, b2 in sm.get_opcodes():
        if op in ("equal", "replace"):
            n = min(a2 - a1, b2 - b1)
            for k in range(n):
                o_, d_ = lo[a1 + k], ld[b1 + k]
                if pode_parear(o_, d_):
                    par[o_["id"]] = d_
                else:                       # classes diferentes (rede × local): retira a do destino e insere a da origem
                    a_inserir.append(o_)
                    ret.append(d_)
            a_inserir += lo[a1 + n:a2]
            ret += ld[b1 + n:b2]
        elif op == "delete":        # só na origem (a) → inserir no destino
            a_inserir += lo[a1:a2]
        elif op == "insert":        # só no destino (b) → retirar
            ret += ld[b1:b2]

    for o in lo:
        d = par.get(o["id"])
        if d is not None and assinatura_linha(o) != assinatura_linha(d):
            dif = [k for k in CAMPOS_COMPARA if valor_cmp(k, o.get(k)) != valor_cmp(k, d.get(k))]
            atual.append({"programa": nome, "break": brk, "item_id": d["id"], "origem_item_id": o["id"],
                          "posicao": d["posicao_item"], "antes": campos(d), "depois": {**campos(o), "origem": d.get("origem")},
                          "diferencas": dif,
                          "troca": "cm_id" in dif})

    # pares de linhas fora do alvo (mesmo CM), só para servir de âncora
    lo_n = [i for i in lo_all if not alvo(i)]
    ld_n = [i for i in ld_all if not alvo(i)]
    par_n = {}
    for bl in SequenceMatcher(a=[x["cm_id"] for x in lo_n], b=[x["cm_id"] for x in ld_n], autojunk=False).get_matching_blocks():
        for k in range(bl.size):
            par_n[lo_n[bl.a + k]["id"]] = ld_n[bl.b + k]
    idx_d = {it["id"]: j for j, it in enumerate(ld_all)}
    inserido_seq = {}
    marcar = {x["id"] for x in a_inserir}

    for i, o in enumerate(lo_all):
        if o["id"] not in marcar:
            continue
        # janela permitida: entre a linha-alvo anterior e a próxima já casadas no destino
        ant = [idx_d[par[x["id"]]["id"]] for x in lo_all[:i] if x["id"] in par]
        prox = [idx_d[par[x["id"]]["id"]] for x in lo_all[i + 1:] if x["id"] in par]
        lim_a, lim_p = (ant[-1] if ant else -1), (prox[0] if prox else len(ld_all))
        ref = linha = None
        for x in reversed(lo_all[:i]):                       # vizinho anterior → abaixo dele
            if x["id"] in par:
                ref, linha = {"tipo": "destino", "item_id": par[x["id"]]["id"]}, "DOWN"
            elif x["id"] in inserido_seq:
                ref, linha = {"tipo": "inserido", "seq": inserido_seq[x["id"]]}, "DOWN"
            elif x["id"] in par_n and lim_a < idx_d[par_n[x["id"]]["id"]] < lim_p:
                ref, linha = {"tipo": "destino", "item_id": par_n[x["id"]]["id"]}, "DOWN"
            if ref:
                break
        if ref is None:
            for x in lo_all[i + 1:]:                          # vizinho seguinte → acima dele
                if x["id"] in par:
                    ref, linha = {"tipo": "destino", "item_id": par[x["id"]]["id"]}, "UP"
                elif x["id"] in par_n and lim_a < idx_d[par_n[x["id"]]["id"]] < lim_p:
                    ref, linha = {"tipo": "destino", "item_id": par_n[x["id"]]["id"]}, "UP"
                if ref:
                    break
        if ref is None and ld_all:                           # sem vizinho em comum: fim do break
            ref, linha = {"tipo": "destino", "item_id": ld_all[-1]["id"]}, "DOWN"
        if ref is None:
            pul.append({"programa": nome, "break": brk, "motivo": "break vazio no destino", **campos(o)})
            continue
        seq = seq0 + len(ins)
        ins.append({"seq": seq, "programa": nome, "break": brk, "ancora": ref, "linha": linha,
                    "item": {k: o.get(k) for k in CAMPOS_ITEM}, "item_origem_id": o["id"]})
        inserido_seq[o["id"]] = seq

    retirar = [{"programa": nome, "break": brk, "item_id": d["id"], "posicao": d["posicao_item"], **campos(d)} for d in ret]
    casados = sum(1 for o in lo if o["id"] in par and par[o["id"]]["cm_id"] == o["cm_id"])
    return atual, ins, retirar, pul, {"alvo_origem": len(lo), "alvo_destino": len(ld), "mesmo_cm": casados}


def tempo_local(itens):
    return sum(int(i.get("tempo") or 0) for i in itens if i.get("origem") == "L" and not i.get("retirado"))


def preparar_sync(session, origem, destino, salvar=True):
    if origem == destino:
        raise ValueError("Origem e destino não podem ser o mesmo roteiro.")
    orig, dest = ler_roteiro(session, origem), ler_roteiro(session, destino)
    ts = agora()
    bo, bd = breaks_por_chave(orig), breaks_por_chave(dest)
    atualizar, insercoes, retirar, pulados, breaks = [], [], [], [], []
    tot = Counter()
    for (kp, kb), (p_o, br_o) in sorted(bo.items(), key=lambda x: (x[1][0]["ordem_programa"], x[0][1])):
        nome = p_o["nome_programa"]
        lo = [i for i in vivos(br_o) if alvo(i)]
        motivo = None
        if (kp, kb) not in bd:
            motivo = "programa inexistente no destino" if not any(k[0] == kp for k in bd) else "break inexistente no destino"
        elif br_o.get("cancelado"):
            motivo = "break cancelado na origem"
        elif ip_pt_break(br_o) and ip_pt_break(bd[(kp, kb)][1]) and ip_pt_break(br_o) != ip_pt_break(bd[(kp, kb)][1]):
            motivo = f"IP/PT diferente ({ip_pt_break(br_o)} × {ip_pt_break(bd[(kp, kb)][1])})"
        if motivo:
            pulados += [{"programa": nome, "break": kb, "motivo": motivo, **campos(o)} for o in lo]
            continue
        br_d = bd[(kp, kb)][1]
        a, ins, r, pul, est = planejar_break(nome, kb, br_o, br_d, len(insercoes))
        atualizar += a; insercoes += ins; retirar += r; pulados += pul
        tot.update(est)
        # tempo local previsto no destino após as operações
        previsto = tempo_local(vivos(br_d)) \
            + sum(int(x["depois"]["tempo"] or 0) * (x["depois"]["origem"] == "L") - int(x["antes"]["tempo"] or 0) * (x["antes"]["origem"] == "L") for x in a) \
            + sum(int(x["item"]["tempo"] or 0) for x in ins if x["item"]["origem"] == "L") \
            - sum(int(x["tempo"] or 0) for x in r if x["origem"] == "L")
        breaks.append({"programa": nome, "break": kb, "ip_pt": ip_pt_break(br_o), **est,
                       "atualizar": len(a), "inserir": len(ins), "retirar": len(r), "diferente": bool(a or ins or r),
                       "local_origem": br_o["total_local"], "local_destino": br_d["total_local"], "local_previsto": previsto})
    casamento = (tot["mesmo_cm"] / max(tot["alvo_origem"], 1)) if tot["alvo_origem"] else 1.0
    # Aviso só quando o formato do CM ID difere de fato (dígito a menos/a mais em relação à origem).
    # Casamento baixo por si só é normal: destino ainda vazio não recebeu o material.
    cms_o = {(i.get("cm_id") or "").strip() for _, br in bo.values() for i in vivos(br) if alvo(i)}
    cms_d = [(i.get("cm_id") or "").strip() for _, br in bd.values() for i in vivos(br) if alvo(i)]
    cortados_o = {c[:-1] for c in cms_o if len(c) > 1}
    fora_formato = sum(1 for c in cms_d if c and c not in cms_o and (c in cortados_o or c[:-1] in cms_o))
    aviso = None
    if fora_formato >= 5 and fora_formato >= 0.3 * len(cms_d):
        aviso = (f"{fora_formato} de {len(cms_d)} linhas-alvo do destino têm o CM ID com um dígito a menos/a mais que na origem "
                 f"(mesmo CM em outro formato; só {casamento:.0%} casam). Corrija o formato antes de executar, "
                 "senão essas linhas serão trocadas.")
    comerciais = mapear_comerciais(dest)
    prep = {"ts": ts, "orig": orig, "dest": dest, "comerciais": comerciais,
            "atualizar": atualizar, "insercoes": insercoes, "retirar": retirar, "pulados": pulados, "breaks": breaks,
            "motivos": dict(Counter(p["motivo"] for p in pulados)), "alvo_origem": tot["alvo_origem"],
            "alvo_destino": tot["alvo_destino"], "casamento": casamento, "aviso": aviso,
            "total_ops": len(atualizar) + len(insercoes) + len(retirar),
            "breaks_diferentes": sum(1 for b in breaks if b["diferente"]),
            "arq_plano": None}
    conferir_plano(prep, dest)
    if salvar or prep["total_ops"]:
        prep["arq_plano"] = str(salvar_json({k: v for k, v in prep.items() if k not in ("orig", "dest")} |
                                            {"origem": origem, "destino": destino, "regra": REGRA},
                                            "planos", f"sync_{origem}_{destino}_{ts}.json"))
    return prep


def conferir_plano(prep, roteiro_destino):
    """Camada 2: cada linha que o plano altera/retira é conferida na leitura atual do destino, e nada
    do que será gravado pode ser comercial. Levanta ViolacaoComercial (antes de qualquer gravação)."""
    for x in prep["atualizar"]:
        loc = localizar(roteiro_destino, x["item_id"])
        if not loc:
            raise ViolacaoComercial(f"Linha {x['item_id']} do plano não existe mais no destino — refaça a simulação.")
        proibir_comercial_local(loc[2], "alterar")
        proibir_comercial_local({**loc[2], **{k: x["depois"][k] for k in x["diferencas"]}}, "transformar uma linha em")
    for x in prep["retirar"]:
        loc = localizar(roteiro_destino, x["item_id"])
        if not loc:
            raise ViolacaoComercial(f"Linha {x['item_id']} do plano não existe mais no destino — refaça a simulação.")
        proibir_comercial_local(loc[2], "retirar")
    for i in prep["insercoes"]:
        proibir_comercial_local(i["item"], "levar para o roteiro")
        if not levavel(i["item"]):
            raise ViolacaoComercial(f"Inserção bloqueada: {i['item'].get('origem')}/{i['item'].get('tipo_midia')} "
                                    f"{i['item'].get('cm_id')} não está na regra (CH, CP ou PT de rede).")


def assinatura_plano(prep):
    return ([(x["item_id"], x["antes"], x["depois"]) for x in prep["atualizar"]],
            [(i["programa"], i["break"], i["linha"], i["ancora"], i["item"]) for i in prep["insercoes"]],
            [x["item_id"] for x in prep["retirar"]])


# ================================================================ execução
def patch_atualizar(session, rid, item_id, dados, item_atual):
    """Barreira: a linha atual não pode ser L/PT, o resultado não pode virar L/PT, e a origem nunca muda."""
    if "origem" in dados:
        raise ViolacaoComercial("Bloqueado: a origem (R/C/L) de uma linha do destino nunca é alterada.")
    proibir_comercial_local(item_atual, "alterar")
    proibir_comercial_local({**item_atual, **dados}, "transformar uma linha em")
    url = f"{config.BASE_URL}/api/roteiros/{rid}/itens/{item_id}/atualizar"
    r = session.patch(url, json=dados, timeout=config.TIMEOUT)
    if r.status_code == 401:
        login(session)
        r = session.patch(url, json=dados, timeout=config.TIMEOUT)
    return r


def aplicar_sync(session, prep, progresso=None):
    """Backup → ATUALIZAR → INSERIR → RETIRAR → validação → log. Para no primeiro erro."""
    origem, destino, ts, dest = prep["orig"]["id"], prep["dest"]["id"], prep["ts"], prep["dest"]
    bkp = salvar_json(dest, "backup", f"roteiro_{destino}_{ts}.json")
    total = prep["total_ops"]
    log, erro, feitos = [], None, 0
    atualizados, inseridos, retirados = [], {}, []

    def avisar(reg):
        nonlocal feitos
        feitos += 1
        reg["seq"] = feitos - 1
        log.append(reg)
        if progresso:
            progresso(feitos, total, reg)

    try:
        vivo = ler_roteiro(session, destino)     # camada 2: confere o plano no estado atual, antes de gravar
        conferir_plano(prep, vivo)
        for x in prep["atualizar"]:
            r = patch_atualizar(session, destino, x["item_id"], {k: x["depois"][k] for k in x["diferencas"]},
                                localizar(vivo, x["item_id"])[2])
            avisar({"op": "atualizar", "programa": x["programa"], "break": x["break"], "cm_id": x["depois"]["cm_id"],
                    "posicao": f"atualizado ({', '.join(x['diferencas'])})", "item_id": x["item_id"], "http": r.status_code})
            if not r.ok:
                raise RuntimeError(f"atualizar {x['antes']['cm_id']}: HTTP {r.status_code} — {r.text[:300]}")
            atualizados.append(x["item_id"])
            time.sleep(0.2)

        if prep["insercoes"]:
            def prog_ins(_n, _t, reg):
                avisar({**reg, "op": "inserir"})
            ins_log = []
            try:
                executar(session, destino, prep["insercoes"], ins_log, inseridos, prog_ins, guarda=proibir_comercial_local)
            finally:
                for reg in ins_log:   # inserções com erro HTTP não passaram pelo progresso
                    if "novo_item_id" not in reg:
                        log.append({**reg, "op": "inserir"})

        motivo = f"Sincronização com a origem (roteiro #{origem})"
        for x in prep["retirar"]:
            r = retirar_item(session, destino, x["item_id"], motivo, vivo, guarda=proibir_comercial_local)
            avisar({"op": "retirar", "programa": x["programa"], "break": x["break"], "cm_id": x["cm_id"],
                    "posicao": "retirado", "item_id": x["item_id"], "http": r.status_code})
            if not r.ok:
                raise RuntimeError(f"retirar {x['cm_id']}: HTTP {r.status_code} — {r.text[:300]}")
            retirados.append(x["item_id"])
            time.sleep(0.2)
    except ViolacaoComercial as e:
        erro = str(e)
    except Exception as e:
        erro = str(e)

    orig_atual = ler_roteiro(session, origem)
    final = ler_roteiro(session, destino)
    val = validar_sync(prep, orig_atual, final, atualizados, inseridos, retirados)

    mapa = carregar_mapa(origem, destino)
    for i in prep["insercoes"]:
        if i["seq"] in inseridos:
            mapa[i["item_origem_id"]] = {"destino_item_id": inseridos[i["seq"]]["id"], "cm_id": i["item"]["cm_id"],
                                         "programa": i["programa"], "break": i["break"], "copiado_em": ts, "retirado_em": None}
    for x in prep["atualizar"]:
        if x["item_id"] in atualizados:
            mapa[x["origem_item_id"]] = {"destino_item_id": x["item_id"], "cm_id": x["depois"]["cm_id"],
                                         "programa": x["programa"], "break": x["break"], "copiado_em": ts, "retirado_em": None}
    salvar_mapa(origem, destino, mapa)
    arq_log = salvar_json({"regra": REGRA, "erro": erro, "validacao": val, "registros": log}, "logs",
                          f"sync_{origem}_{destino}_{ts}.json")
    return {"erro": erro, "validacao": val, "registros": log, "total_alvo": total,
            "arq_backup": str(bkp), "arq_log": str(arq_log)}


# ================================================================ validação
def validar_sync(prep, orig, final, atualizados, inseridos, retirados):
    antes = prep["dest"]
    problemas = []
    # 1. comerciais locais L/PT intactos + nada retirado fora do plano + ordem dos demais itens
    vl = validar_locais(antes, final, retirados)
    problemas += vl["problemas"]
    # 1b. TODOS os L/PT: nenhum alterado, retirado, remanejado ou novo
    vc = validar_comerciais_locais(antes, final)
    problemas = vc["problemas"] + problemas

    # 2. linhas fora do plano não mudaram de conteúdo
    tocados = set(atualizados) | set(retirados)
    fa = {it["id"]: it for p in antes["programas"] for b in p["breaks"] for it in b["itens"]}
    ff = {it["id"]: it for p in final["programas"] for b in p["breaks"] for it in b["itens"]}
    for iid, a in fa.items():
        if iid in tocados or iid not in ff:
            continue
        dif = [k for k in CAMPOS_SYNC if a.get(k) != ff[iid].get(k)]
        if dif:
            problemas.append({"erro": f"linha fora do plano alterada: {dif}", "cm_id": a.get("cm_id"), "id": iid})

    # 3. linhas-alvo idênticas à origem em cada break sincronizado
    pulados = {(chave_prog(p["programa"]), p["break"]) for p in prep["pulados"] if p["motivo"] != "break vazio no destino"}
    bo, bf = breaks_por_chave(orig), breaks_por_chave(final)
    identicos = total = 0
    for k, (p_o, br_o) in bo.items():
        if k in pulados or k not in bf or br_o.get("cancelado"):
            continue
        total += 1
        so = [assinatura_linha(i) for i in vivos(br_o) if alvo(i)]
        sf = [assinatura_linha(i) for i in vivos(bf[k][1]) if alvo(i)]
        if so == sf:
            identicos += 1
        else:
            problemas.append({"erro": "linhas-alvo diferentes da origem", "programa": p_o["nome_programa"], "break": k[1],
                              "origem": [s[0] + f" {s[2]}s" for s in so], "destino": [s[0] + f" {s[2]}s" for s in sf]})
    houve_mudanca_origem = orig.get("atualizado_em") != prep["orig"].get("atualizado_em")
    return {"ok": not problemas, "problemas": problemas[:60],
            "comerciais_locais_antes": vl["comerciais_locais_antes"], "comerciais_locais_depois": vl["comerciais_locais_depois"],
            "comerciais_antes": vc["antes"], "comerciais_depois": vc["depois"],
            "comerciais_ok": vc["ok"],
            "contagem_por_break_igual": not any("comercial" in (p.get("erro") or "") for p in vl["problemas"]),
            "midias_inseridas": len(inseridos), "atualizados": len(atualizados), "retirados": len(retirados),
            "breaks_identicos": identicos, "breaks_total": total,
            "itens_roteiro_antes": len(ids_itens(antes)), "itens_roteiro_depois": len(ids_itens(final)),
            "origem_mudou_durante": houve_mudanca_origem}


# ================================================================ CLI
def imprimir(prep):
    print(f"Origem #{prep['orig']['id']} → destino #{prep['dest']['id']} | regra: {REGRA}")
    print(f"Linhas-alvo: origem {prep['alvo_origem']} · destino {prep['alvo_destino']} · mesmo CM {prep['casamento']:.0%}")
    print(f"Breaks diferentes: {prep['breaks_diferentes']} de {len(prep['breaks'])} | "
          f"ATUALIZAR {len(prep['atualizar'])} · INSERIR {len(prep['insercoes'])} · RETIRAR {len(prep['retirar'])} · pulados {len(prep['pulados'])} {prep['motivos']}")
    if prep["aviso"]:
        print("AVISO:", prep["aviso"])
    for x in prep["atualizar"]:
        print(f"  ATUALIZAR {x['programa'][:24]:24} brk{x['break']:<2} {x['antes']['cm_id']} {x['antes']['tempo']}s -> "
              f"{x['depois']['cm_id']} {x['depois']['tempo']}s  {x['diferencas']}")
    for i in prep["insercoes"]:
        it = i["item"]
        print(f"  INSERIR   {i['programa'][:24]:24} brk{i['break']:<2} {it['origem']}/{it['tipo_midia']} {it['cm_id']} {it['tempo']}s ({i['linha']})")
    for x in prep["retirar"]:
        print(f"  RETIRAR   {x['programa'][:24]:24} brk{x['break']:<2} {x['origem']}/{x['tipo_midia']} {x['cm_id']} {x['tempo']}s")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--origem", type=int, required=True)
    ap.add_argument("--destino", type=int, required=True)
    ap.add_argument("--executar", action="store_true")
    a = ap.parse_args()
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    s = criar_sessao()
    prep = preparar_sync(s, a.origem, a.destino)
    imprimir(prep)
    if not a.executar or not prep["total_ops"]:
        print("\n(simulação — use --executar para gravar)" if prep["total_ops"] else "\nNada a fazer.")
        return
    res = aplicar_sync(s, prep, lambda n, t, r: print(f"  [{n}/{t}] {r['op']:9} {r['programa']} brk {r['break']} {r['cm_id']}: HTTP {r['http']}"))
    v = res["validacao"]
    print(f"\nValidação: {'OK' if v['ok'] and not res['erro'] else 'FALHOU'} | breaks idênticos {v['breaks_identicos']}/{v['breaks_total']} | "
          f"comerciais PT {v['comerciais_antes']} = {v['comerciais_depois']} ({'intactos' if v['comerciais_ok'] else 'VIOLAÇÃO'}) | erro: {res['erro']}")
    for p in v["problemas"][:20]:
        print("  ", p)
    print("Backup:", res["arq_backup"], "\nLog:", res["arq_log"])


if __name__ == "__main__":
    main()
