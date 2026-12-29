"""Limpeza de uma execução anterior: retira do destino os itens que o script inseriu
e que NÃO são 'INCLUÍDO POR' (regra antiga copiava material a mais).

Os itens 'INCLUÍDO POR' corretos são mantidos e registrados no mapa de cópias
(para o monitor não copiá-los de novo e para espelhar retiradas futuras).

Uso:
  python -m src.limpeza --log data/logs/execucao_697_698_20261201_195918.json             # só lista
  python -m src.limpeza --log data/logs/execucao_697_698_20261201_195918.json --executar   # retira
"""
import argparse
import json
from pathlib import Path

from src.auth import criar_sessao
from src.replicar import (agora, aplicar_retiradas, carregar_mapa, copiavel, eh_local_pt, ler_roteiro,
                          localizar, salvar_json, salvar_mapa)

MOTIVO = "Inserção indevida pelo replicador (não era INCLUÍDO POR)"


def analisar(session, arq_log):
    arq_log = Path(arq_log)
    nome = arq_log.stem                          # execucao_<origem>_<destino>_<ts>
    _, origem, destino, ts = nome.split("_", 3)
    origem, destino = int(origem), int(destino)
    plano = json.loads((arq_log.parent.parent / "planos" / f"plano_{origem}_{destino}_{ts}.json").read_text(encoding="utf-8"))
    log = json.loads(arq_log.read_text(encoding="utf-8"))
    por_seq = {i["seq"]: i for i in plano["insercoes"]}

    dest = ler_roteiro(session, destino)
    manter, retirar, ausentes = [], [], []
    for reg in log["registros"]:
        if "novo_item_id" not in reg:
            continue
        ins = por_seq[reg["seq"]]
        loc = localizar(dest, reg["novo_item_id"])
        if not loc:
            ausentes.append(reg["novo_item_id"])
            continue
        p, br, it = loc
        linha = {"origem_item_id": ins["item_origem_id"], "destino_item_id": it["id"], "cm_id": it["cm_id"],
                 "titulo_midia": it["titulo_midia"], "origem": it["origem"], "tipo_midia": it["tipo_midia"],
                 "cliente_controlador": ins["item"]["cliente_controlador"], "programa": p["nome_programa"],
                 "break": br["ordem_break"], "posicao_item": it["posicao_item"], "ja_retirado": bool(it.get("retirado"))}
        if copiavel(ins["item"]):
            manter.append(linha)
        elif not eh_local_pt(it):
            retirar.append(linha)
    return origem, destino, ts, manter, retirar, ausentes


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--log", required=True, help="Log da execução a limpar (data/logs/execucao_*.json)")
    ap.add_argument("--executar", action="store_true", help="Retira os itens indevidos (padrão: só lista)")
    ap.add_argument("--limite", type=int, default=None, help="Retira só os N primeiros")
    args = ap.parse_args()

    session = criar_sessao()
    origem, destino, ts_exec, manter, retirar, ausentes = analisar(session, args.log)
    pendentes = [r for r in retirar if not r["ja_retirado"]]
    ts = agora()
    arq = salvar_json({"origem": origem, "destino": destino, "execucao": ts_exec, "gerado_em": ts,
                       "manter_incluido_por": manter, "retirar": retirar, "nao_encontrados": ausentes},
                      "limpeza", f"limpeza_{origem}_{destino}_{ts}.json")
    print(f"Execução {origem} -> {destino} ({ts_exec})")
    print(f"  manter ('INCLUÍDO POR'): {len(manter)}")
    print(f"  retirar (inseridos a mais): {len(retirar)}  | já retirados: {len(retirar) - len(pendentes)} | pendentes: {len(pendentes)}")
    print(f"  não encontrados no destino: {len(ausentes)}")
    print(f"Lista: {arq}")

    # registra os corretos no mapa de cópias
    mapa = carregar_mapa(origem, destino)
    for m in manter:
        mapa.setdefault(m["origem_item_id"], {"destino_item_id": m["destino_item_id"], "cm_id": m["cm_id"],
                                              "programa": m["programa"], "break": m["break"],
                                              "copiado_em": ts_exec, "retirado_em": None})
    salvar_mapa(origem, destino, mapa)
    print(f"Mapa de cópias atualizado: {len(mapa)} item(ns)")

    if not args.executar:
        print("\nSÓ LISTAGEM: nada foi retirado. Use --executar para retirar.")
        return
    alvo = pendentes[: args.limite] if args.limite else pendentes
    if not alvo:
        print("Nada a retirar.")
        return
    salvar_json(ler_roteiro(session, destino), "backup", f"roteiro_{destino}_{ts}_antes_limpeza.json")
    res = aplicar_retiradas(session, origem, destino, alvo, None, motivo=MOTIVO,
                            progresso=lambda n, t, r: print(f"  [{n}/{t}] retirado {r['programa']} brk {r['break']} {r['cm_id']}"))
    salvar_json(res, "logs", f"limpeza_{origem}_{destino}_{ts}.json")
    v = res["validacao"]
    print(f"\nRetirados: {v['retirados']}/{len(alvo)} | erro: {res['erro']}")
    print(f"Comerciais locais: {v['comerciais_locais_antes']} antes / {v['comerciais_locais_depois']} depois")
    print("VALIDAÇÃO OK" if v["ok"] else f"VALIDAÇÃO FALHOU: {v['problemas'][:10]}")


if __name__ == "__main__":
    main()
