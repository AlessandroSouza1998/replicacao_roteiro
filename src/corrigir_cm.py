"""Corrige CM IDs com um dígito a mais em um roteiro (retira o último dígito).

Padrões esperados (prefixo -> qtd. de dígitos):
    CM + 6  (CM470454)      CM4704541  -> CM470454
    P  + 7  (P0274015)      P02740151  -> P0274015
    L  + 6  (L011752)       L0117521   -> L011752
Só é alterado quem tem EXATAMENTE 1 dígito a mais que o padrão. Placeholders
("00000", "-", "---"...) e qualquer outro formato ficam intactos.
REGRA INVIOLÁVEL: comerciais (todo tipo PT: L/PT, R/PT, C/PT) NUNCA são alterados — ficam fora do plano,
cada gravação é barrada se a linha for comercial e a validação confere todos os comerciais depois.

Uso:
    python -m src.corrigir_cm --id 705             # só mostra o que mudaria
    python -m src.corrigir_cm --id 705 --executar  # grava (backup + validação)
"""
import argparse
import re

from src import config
from src.auth import criar_sessao, login
from src.replicar import (ViolacaoComercial, agora, eh_comercial, ler_roteiro, localizar, proibir_comercial,
                          salvar_json, validar_comerciais)

PADROES = {"CM": 6, "P": 7, "L": 6}
RE_CM = re.compile(r"^(CM|P|L)(\d+)$")


def corrigido(cm_id):
    """Retorna o cm_id sem o último dígito se estiver fora do padrão; senão None."""
    m = RE_CM.match((cm_id or "").strip().upper())
    if not m:
        return None
    pref, dig = m.groups()
    if len(dig) == PADROES[pref] + 1:
        return cm_id.strip()[:-1]
    return None


def linhas(rot):
    for p in sorted(rot.get("programas", []), key=lambda x: x.get("ordem_programa", 0)):
        for b in sorted(p.get("breaks", []), key=lambda x: x["ordem_break"]):
            for i in sorted(b.get("itens", []), key=lambda x: x["posicao_item"]):
                yield p, b, i


RE_GERAL = re.compile(r"^[A-Z]+\d+$")


def cortar_ultimo(cm_id):
    """Modo --todos: retira o último dígito de qualquer CM ID letras+dígitos."""
    cm = (cm_id or "").strip()
    return cm[:-1] if RE_GERAL.match(cm.upper()) and len(cm) > 2 else None


def comerciais_ignorados(rot, todos=False, origens=None):
    """Comerciais (tipo PT) que teriam o CM alterado pela regra escolhida — ficam de fora (bloqueados)."""
    return sum(1 for _, _, i in linhas(rot) if eh_comercial(i) and (not origens or i.get("origem") in origens)
               and (cortar_ultimo if todos else corrigido)(i.get("cm_id")))


def planejar(rot, todos=False, origens=None):
    plano = []
    for p, b, i in linhas(rot):
        if origens and i.get("origem") not in origens:
            continue
        if eh_comercial(i):          # REGRA INVIOLÁVEL: comercial nunca é alterado
            continue
        novo = (cortar_ultimo if todos else corrigido)(i.get("cm_id"))
        if novo:
            plano.append({
                "item_id": i["id"], "programa": p.get("nome_programa"), "break": b["ordem_break"],
                "posicao": i["posicao_item"], "origem": i.get("origem"), "tipo_midia": i.get("tipo_midia"),
                "titulo_midia": i.get("titulo_midia"), "cm_antes": i["cm_id"], "cm_depois": novo,
            })
    return plano


def atualizar(session, rid, item, cm_id):
    """`item` é a linha conferida na leitura atual do roteiro; comercial é bloqueado antes de gravar."""
    proibir_comercial(item, "alterar o CM ID de")
    url = f"{config.BASE_URL}/api/roteiros/{rid}/itens/{item['id']}/atualizar"
    r = session.patch(url, json={"cm_id": cm_id}, timeout=config.TIMEOUT)
    if r.status_code == 401:
        login(session)
        r = session.patch(url, json={"cm_id": cm_id}, timeout=config.TIMEOUT)
    return r


def foto(rot):
    """item_id -> (programa, break, posicao, cm_id, demais campos) para validar."""
    return {i["id"]: (p.get("nome_programa"), b["ordem_break"], i["posicao_item"], i.get("cm_id"),
                      i.get("origem"), i.get("tipo_midia"), i.get("tempo"), i.get("titulo_midia"))
            for p, b, i in linhas(rot)}


def validar(antes, depois, plano):
    esperado = {x["item_id"]: x["cm_depois"] for x in plano}
    erros = []
    if set(antes) != set(depois):
        erros.append(f"itens diferentes: sumiram {len(set(antes) - set(depois))}, surgiram {len(set(depois) - set(antes))}")
    for iid in set(antes) & set(depois):
        a, d = antes[iid], depois[iid]
        cm_ok = esperado.get(iid, a[3])
        if d[3] != cm_ok:
            erros.append(f"{iid}: cm_id {d[3]!r}, esperado {cm_ok!r}")
        if a[:3] != d[:3] or a[4:] != d[4:]:
            erros.append(f"{iid}: outros campos/posição mudaram {a} -> {d}")
    return {"ok": not erros, "alterados": sum(1 for i, c in esperado.items() if depois.get(i, (0,) * 4)[3] == c),
            "esperados": len(esperado), "erros": erros[:50]}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--id", type=int, required=True, help="ID do roteiro")
    ap.add_argument("--executar", action="store_true", help="grava as alterações")
    ap.add_argument("--todos", action="store_true", help="corta o último dígito de TODO CM ID (não só os fora do padrão)")
    ap.add_argument("--origens", default="", help="ex.: L,R,C (vazio = todas)")
    a = ap.parse_args()

    s = criar_sessao()
    rot = ler_roteiro(s, a.id)
    origens = {o.strip().upper() for o in a.origens.split(",") if o.strip()}
    plano = planejar(rot, a.todos, origens)
    total = sum(1 for _ in linhas(rot))
    from collections import Counter
    print(f"Roteiro #{a.id}: {total} linhas | {len(plano)} CM IDs a alterar "
          f"({'TODOS' if a.todos else 'só com dígito a mais'}) | por origem: {dict(Counter(x['origem'] for x in plano))}")
    print(f"  comerciais (tipo PT) bloqueados — nunca alterados: {comerciais_ignorados(rot, a.todos, origens)}")
    if a.todos:
        ign = [(i.get("origem"), i.get("cm_id")) for _, _, i in linhas(rot)
               if (not origens or i.get("origem") in origens) and not cortar_ultimo(i.get("cm_id"))]
        print(f"  ignorados (formato sem letras+dígitos): {len(ign)} {sorted(set(c for _, c in ign))}")
    for x in plano:
        print(f"  {x['programa'][:28]:28} brk{x['break']:<3} pos{x['posicao']:<3} {x['origem']}/{x['tipo_midia']:3} "
              f"{x['cm_antes']} -> {x['cm_depois']}  {(x['titulo_midia'] or '')[:40]}")
    if not plano or not a.executar:
        if plano:
            print("\n(simulação — use --executar para gravar)")
        return

    def prog(n, total, reg):
        print(f"  [{n}/{total}] {reg['cm_antes']} -> {reg['cm_depois']}: HTTP {reg['http']}")

    res = gravar(s, a.id, rot, plano, prog)
    print(f"\nBackup: {res['backup']}")
    val = res["validacao"]
    print(f"\nValidação: {'OK' if val['ok'] else 'FALHOU'} — {val['alterados']}/{len(plano)} alterados · comerciais {val['comerciais']}")
    for e in val["erros"]:
        print("  ", e)
    print(f"Log: {res['log']}")


def gravar(session, rid, rot, plano, progresso=None):
    """Backup -> PATCH de cada linha -> releitura e validação -> log."""
    ts = agora()
    bkp = salvar_json(rot, "backup", f"cm_{rid}_{ts}.json")
    registros, erro = [], None
    try:
        vivo = ler_roteiro(session, rid)     # confere o plano inteiro no estado atual antes de gravar
        for x in plano:
            loc = localizar(vivo, x["item_id"])
            if not loc:
                raise ViolacaoComercial(f"Linha {x['item_id']} não existe mais no roteiro — refaça a simulação.")
            proibir_comercial(loc[2], "alterar o CM ID de")
        for n, x in enumerate(plano, 1):
            r = atualizar(session, rid, localizar(vivo, x["item_id"])[2], x["cm_depois"])
            registros.append({**x, "http": r.status_code, "resposta": r.text[:300]})
            if progresso:
                progresso(n, len(plano), registros[-1])
    except ViolacaoComercial as e:
        erro = str(e)
    depois = ler_roteiro(session, rid)
    val = validar(foto(rot), foto(depois), [x for x in registros if x["http"] < 300])
    vc = validar_comerciais(rot, depois)
    val["erros"] = [p["erro"] + f" {p.get('cm_id')} ({p.get('programa')} brk {p.get('break')})" for p in vc["problemas"]] + val["erros"]
    if erro:
        val["erros"].insert(0, erro)
    val["ok"] = val["ok"] and vc["ok"] and not erro
    val["comerciais"] = f"{vc['comerciais_antes']} = {vc['comerciais_depois']}" + ("" if vc["ok"] else " — VIOLAÇÃO")
    log = salvar_json({"roteiro": rid, "backup": str(bkp), "registros": registros, "validacao": val},
                      "logs", f"corrigir_cm_{rid}_{ts}.json")
    return {"backup": str(bkp), "log": str(log), "validacao": val,
            "falhas_http": [r for r in registros if r["http"] >= 300]}


if __name__ == "__main__":
    main()
