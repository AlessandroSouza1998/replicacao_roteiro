function esc(s) { return String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])); }

// ---------- Tela 1: filtros, seleção múltipla de destinos e validação
(function () {
  const form = document.getElementById("form-sim");
  if (!form) return;
  const fData = document.getElementById("filtro-data");
  const fTexto = document.getElementById("filtro-texto");
  const origem = document.getElementById("origem");
  const itens = [...document.querySelectorAll(".item-destino")];
  const contador = document.getElementById("contador-destinos");
  const chips = document.getElementById("selecionados");
  const erro = document.getElementById("erro-form");

  const passa = el => {
    const d = fData.value, t = fTexto.value.trim().toUpperCase();
    return (!d || el.dataset.data === d) && (!t || el.dataset.busca.includes(t));
  };

  function filtrar() {
    [...origem.options].forEach(op => { if (op.value) op.hidden = !passa(op) && !op.selected; });
    itens.forEach(el => { el.hidden = !passa(el) && !el.querySelector("input").checked; });
    sincronizar();
  }

  function sincronizar() {
    itens.forEach(el => {
      const cb = el.querySelector("input");
      const ehOrigem = cb.value === origem.value;
      if (ehOrigem) cb.checked = false;
      const emUso = !!el.dataset.emUso;          // já está num grupo de replicação automática ligado
      if (emUso) cb.checked = false;
      cb.disabled = ehOrigem || emUso;
      el.classList.toggle("marcado", cb.checked);
      el.classList.toggle("desabilitado", ehOrigem || emUso);
    });
    const marcados = itens.filter(el => el.querySelector("input").checked);
    contador.textContent = `${marcados.length} selecionado(s)`;
    chips.innerHTML = marcados.length
      ? "<span class='rotulo'>Destinos:</span> " + marcados.map(el => {
          const v = el.querySelector("input").value;
          return `<span class="chip">${esc(el.querySelector("span").textContent.trim())}
                  <button type="button" data-desmarcar="${v}" title="Remover">×</button></span>`;
        }).join("")
      : "";
  }

  fData.addEventListener("change", filtrar);
  fTexto.addEventListener("input", filtrar);
  origem.addEventListener("change", sincronizar);
  itens.forEach(el => el.querySelector("input").addEventListener("change", sincronizar));
  chips.addEventListener("click", e => {
    const v = e.target.dataset.desmarcar;
    if (!v) return;
    itens.find(el => el.querySelector("input").value === v).querySelector("input").checked = false;
    filtrar();
  });
  document.getElementById("marcar-visiveis").addEventListener("click", () => {
    itens.forEach(el => { const cb = el.querySelector("input"); if (!el.hidden && !cb.disabled) cb.checked = true; });
    sincronizar();
  });
  document.getElementById("limpar-destinos").addEventListener("click", () => {
    itens.forEach(el => { el.querySelector("input").checked = false; });
    filtrar();
  });

  form.addEventListener("submit", e => {
    const n = itens.filter(el => el.querySelector("input").checked).length;
    let msg = "";
    if (!origem.value) msg = "Selecione o roteiro de origem.";
    else if (!n) msg = "Selecione pelo menos um roteiro de destino.";
    const monitorar = e.submitter && e.submitter.id === "btn-mon";
    if (!msg && monitorar && document.getElementById("conf-mon").value.trim().toUpperCase() !== "EXECUTAR")
      msg = "Para iniciar o monitoramento, digite EXECUTAR no campo de confirmação.";
    if (msg) { e.preventDefault(); erro.textContent = msg; erro.hidden = false; return; }
    const btn = monitorar ? e.submitter : document.getElementById("btn-sim");
    btn.textContent = monitorar ? "Iniciando…" : `Simulando ${n} destino(s)…`; btn.classList.add("carregando");
  });
  sincronizar();
})();

// ---------- Tela 2: filtro das tabelas e estados dos botões
document.querySelectorAll(".filtro-tabela").forEach(inp => {
  const tab = document.getElementById(inp.dataset.tabela);
  inp.addEventListener("input", () => {
    const t = inp.value.trim().toUpperCase();
    tab.querySelectorAll("tbody tr").forEach(tr => { tr.hidden = t && !tr.textContent.toUpperCase().includes(t); });
  });
});
document.querySelectorAll(".form-exec, .form-atualizar").forEach(f => f.addEventListener("submit", () => {
  const b = f.querySelector("button");
  b.textContent = f.classList.contains("form-atualizar") ? "Atualizando…" : "Preparando…";
  b.classList.add("carregando");
}));

// ---------- Tela 3: acompanhamento da execução (vários destinos)
function acompanharExecucao(url) {
  const $ = id => document.getElementById(id);

  function renderDestino(d) {
    const box = $("exec-" + d.id);
    if (!box) return;
    const q = c => box.querySelector(`[data-campo="${c}"]`);
    const st = q("status");
    st.textContent = d.status; st.className = "status status-" + d.status;
    q("barra").style.width = (d.total ? Math.round(100 * d.feitos / d.total) : (d.resultado ? 100 : 0)) + "%";
    q("feitos").textContent = d.feitos;
    if (d.status === "executando") q("recentes-box").open = true;
    if (d.recentes.length) {
      q("recentes").innerHTML = d.recentes.map(r =>
        `<tr><td>${r.seq + 1}</td><td>${esc(r.programa)}</td><td>${r.break}</td><td><code>${esc(r.cm_id)}</code></td>` +
        `<td>${esc(r.op ?? "")} ${esc(r.posicao ?? "")}</td><td>${r.http}</td></tr>`).join("");
    }
    if (d.status === "cancelado") {
      q("resultado").hidden = false;
      q("veredito").className = "veredito falha";
      q("veredito").textContent = "Não executado: um destino anterior falhou.";
      return;
    }
    if (!d.resultado) return;
    q("resultado").hidden = false;
    q("recentes-box").open = false;
    const r = d.resultado, v = r.validacao;
    if (!v) {
      q("veredito").className = "veredito falha";
      q("veredito").textContent = "Execução interrompida: " + (r.erro || "erro desconhecido");
      return;
    }
    const ok = v.ok && !r.erro;
    q("veredito").className = "veredito " + (ok ? "ok" : "falha");
    q("veredito").textContent = ok
      ? "VALIDAÇÃO OK — linhas-alvo idênticas à origem e nenhum comercial local (L/PT) alterado, removido ou deslocado."
      : (r.erro ? "Execução interrompida: " + r.erro + " — " : "") + `Validação encontrou ${v.problemas.length} problema(s).`;
    q("metricas").innerHTML = [
      ...(v.comerciais_ok !== undefined ? [["Comerciais (tipo PT) intactos", v.comerciais_ok ? `SIM · ${v.comerciais_antes} = ${v.comerciais_depois}` : "VIOLAÇÃO", v.comerciais_ok ? "bom" : "ruim"]] : []),
      ["Comerciais locais antes", v.comerciais_locais_antes, ""],
      ["Comerciais locais depois", v.comerciais_locais_depois, v.comerciais_locais_antes === v.comerciais_locais_depois ? "bom" : "ruim"],
      ["Contagem por break igual", v.contagem_por_break_igual ? "SIM" : "NÃO", v.contagem_por_break_igual ? "bom" : "ruim"],
      ...(v.breaks_total !== undefined ? [
        ["Breaks idênticos à origem", `${v.breaks_identicos}/${v.breaks_total}`, v.breaks_identicos === v.breaks_total ? "bom" : "ruim"],
        ["Operações", `${v.atualizados + v.midias_inseridas + v.retirados}/${r.total_alvo}`,
          v.atualizados + v.midias_inseridas + v.retirados === r.total_alvo ? "bom" : "ruim"],
        ["Atualizados · inseridos · retirados", `${v.atualizados} · ${v.midias_inseridas} · ${v.retirados}`, ""],
      ] : [["Mídias inseridas", `${v.midias_inseridas}/${r.total_alvo}`, v.midias_inseridas === r.total_alvo ? "bom" : "ruim"]]),
      ["Itens no roteiro", `${v.itens_roteiro_antes} → ${v.itens_roteiro_depois}`, ""],
      ...(r.ajuste ? [
        ["L/CP retirados (ajuste de tempo)", `${r.ajuste.validacao.retirados}/${r.ajuste.resumo.linhas_retirar}`,
          r.ajuste.validacao.retirados === r.ajuste.resumo.linhas_retirar ? "bom" : "ruim"],
        ["Breaks com tempo local da origem", `${r.ajuste.resumo.iguais + r.ajuste.resumo.a_ajustar}/${r.ajuste.resumo.breaks}`, ""],
        ["Breaks com alerta de tempo", r.ajuste.resumo.abaixo + r.ajuste.resumo.sem_cp, (r.ajuste.resumo.abaixo + r.ajuste.resumo.sem_cp) ? "ruim" : "bom"],
      ] : []),
    ].map(([t, n, c]) => `<div class="metrica ${c}"><span>${t}</span><b>${n}</b></div>`).join("");
    if (v.problemas.length) {
      q("problemas").innerHTML = `<div class="tabela-wrap baixa"><table><thead><tr><th>Erro</th><th>CM</th><th>Programa</th><th>Break</th><th>Detalhes</th></tr></thead><tbody>` +
        v.problemas.map(p => {
          const { erro, cm_id, programa, break: brk, ...resto } = p;
          return `<tr><td>${esc(erro)}</td><td><code>${esc(cm_id)}</code></td><td>${esc(programa)}</td><td>${esc(brk)}</td><td><code>${esc(JSON.stringify(resto))}</code></td></tr>`;
        }).join("") + `</tbody></table></div>`;
    }
    q("arquivos").innerHTML = (r.arq_backup ? `<li>Backup: <code>${esc(r.arq_backup)}</code></li>` : "") +
      (r.arq_log ? `<li>Log: <code>${esc(r.arq_log)}</code></li>` : "");
  }

  async function tick() {
    let j;
    try { j = await (await fetch(url)).json(); } catch { return setTimeout(tick, 3000); }
    const total = j.destinos.reduce((s, d) => s + d.total, 0);
    const feitos = j.destinos.reduce((s, d) => s + d.feitos, 0);
    const concluidos = j.destinos.filter(d => ["concluido", "falhou", "cancelado"].includes(d.status)).length;
    $("barra").style.width = (total ? Math.round(100 * feitos / total) : 100) + "%";
    $("progresso-geral").innerHTML = `<b>${feitos}</b> de <b>${total}</b> operações · <b>${concluidos}</b> de <b>${j.destinos.length}</b> destino(s) finalizado(s)`;
    $("status").textContent = j.status; $("status").className = "status status-" + j.status;
    j.destinos.forEach(renderDestino);
    if (j.status === "executando") return setTimeout(tick, 1500);
    $("bloco-fim").hidden = false;
    const ok = j.status === "concluido";
    $("veredito-geral").className = "veredito " + (ok ? "ok" : "falha");
    $("veredito-geral").textContent = ok
      ? `Todos os ${j.destinos.length} destino(s) foram executados e validados com sucesso.`
      : "Execução finalizada com falha. Veja os detalhes de cada destino acima.";
  }
  tick();
}

// ---------- Componentes de visualização de processos
const ICONE_EV = { inserido: "＋", retirado: "−", atualizado: "✎", movido: "⇅", ok: "✓", erro: "✕", aviso: "!", info: "•" };
const ROTULO_STATUS = { monitorando: "ao vivo", replicando: "replicando", iniciando: "iniciando", parado: "parado",
  falhou: "falhou", executando: "executando", concluido: "concluído", aguardando: "aguardando", cancelado: "cancelado" };
const statusHtml = s => `<span class="status status-${s}">${ROTULO_STATUS[s] || s}</span>`;

function contasHtml(t) {
  t = t || {};
  const c = (cl, sim, n, tit) => `<span class="conta ${cl}${n ? "" : " zero"}" title="${tit}">${sim}${n || 0}</span>`;
  return `<div class="contas">${c("ins", "＋", t.inseridos, "inseridos")}${c("ret", "−", t.retirados, "retirados")}` +
         `${c("atu", "✎", t.atualizados, "atualizados")}${c("mov", "⇅", t.movidos, "movidos")}</div>`;
}

function diagramaGrupo(g) {
  const dest = g.destinos.map(d => `<div class="no no-destino"><div><span class="rotulo">Destino</span><b>#${d}</b>` +
    `<span>${esc(g.nomes[d] || "…")}</span></div>${contasHtml(g.totais[d])}</div>`).join("");
  return `<div class="diagrama ${(g.vivo ?? ["monitorando", "replicando", "iniciando"].includes(g.status)) ? "vivo" : ""} ${g.status === "falhou" ? "falhou" : ""}"><div class="no no-origem"><span class="rotulo">Origem</span><b>#${g.origem}</b>` +
    `<span>${esc(g.nome_origem || "")}</span></div><div class="conectores"></div><div class="no-destinos">${dest}</div></div>`;
}

function eventoHtml(ev, comDestino = true) {
  return `<li class="ev ev-${ev.tipo}" data-tipo="${ev.tipo}"><span class="ev-hora">${ev.hora}</span><span class="ev-ic">${ICONE_EV[ev.tipo] || "•"}</span>` +
    `<span>${comDestino && ev.destino ? `<span class="ev-dest">#${ev.destino}</span> · ` : ""}${esc(ev.msg)}` +
    (ev.detalhes && ev.detalhes.problemas && ev.detalhes.problemas.length
      ? `<code class="ev-det">${esc(JSON.stringify(ev.detalhes.problemas))}</code>` : "") +
    (ev.detalhes && ev.detalhes.log ? `<small class="ev-log">${esc(ev.detalhes.log)}</small>` : "") + `</span></li>`;
}

// ---------- Painel de processos (tela inicial)
function acompanharPainel(url, urlAutomatica) {
  const $ = id => document.getElementById(id);
  const somaTotais = g => Object.values(g.totais || {}).reduce((s, t) =>
    s + (t.inseridos || 0) + (t.retirados || 0) + (t.atualizados || 0) + (t.movidos || 0), 0);

  function cardGrupo(g) {
    const ult = g.eventos[0];
    return `<div class="proc ${g.vivo ? "vivo" : ""} ${g.status === "falhou" ? "falhou" : ""}">
      <div class="proc-topo"><div class="proc-titulo">${statusHtml(g.status)} Grupo da origem #${g.origem}
        <small>desde ${esc(g.inicio)} · a cada ${g.intervalo}s · ${g.ciclos} ciclo(s)</small></div>
        <div class="botoes"><a class="btn btn-pequeno" href="${g.url}">Abrir painel</a>
        ${g.vivo ? `<form method="post" action="${g.parar}" class="inline" onsubmit="return confirm('Parar a replicação automática da origem #${g.origem}?')">
          <button class="btn btn-pequeno btn-perigo">■ Parar</button></form>` : ""}</div></div>
      ${diagramaGrupo(g)}
      <div class="proc-rodape"><div class="ultimo-ev">${ult ? `<span class="ev-ic">${ICONE_EV[ult.tipo] || "•"}</span><span>${esc(ult.hora)} · ${ult.destino ? "#" + ult.destino + " · " : ""}${esc(ult.msg)}</span>` : "<span>Sem eventos ainda.</span>"}</div>
        <span>última verificação ${esc(g.ultima_verificacao || "—")}</span></div></div>`;
  }

  function cardExec(j) {
    const total = j.destinos.reduce((s, d) => s + d.total, 0), feitos = j.destinos.reduce((s, d) => s + d.feitos, 0);
    const dest = j.destinos.map(d => {
      const pct = d.total ? Math.round(100 * d.feitos / d.total) : (d.status === "concluido" ? 100 : 0);
      return `<div class="no no-destino"><div><span class="rotulo">Destino</span><b>#${d.id}</b><span>${esc(d.nome_praca)} · ${esc(d.data)}</span></div>` +
        `<div>${statusHtml(d.status)}</div><div class="barra-mini"><i style="width:${pct}%"></i></div></div>`;
    }).join("");
    return `<div class="proc ${j.status === "executando" ? "vivo" : ""} ${j.status === "falhou" ? "falhou" : ""}">
      <div class="proc-topo"><div class="proc-titulo">${statusHtml(j.status)} Execução manual <small>início ${esc(j.inicio)} · ${feitos}/${total} operações</small></div>
        <a class="btn btn-pequeno" href="${j.url}">Detalhes</a></div>
      <div class="diagrama"><div class="no no-origem"><span class="rotulo">Origem</span><b>#${j.origem.id}</b><span>${esc(j.origem.nome_praca)} · ${esc(j.origem.data)}</span></div>
        <div class="conectores"></div><div class="no-destinos">${dest}</div></div></div>`;
  }

  function cardCm(t) {
    const pct = t.total ? Math.round(100 * t.feitos / t.total) : 100;
    return `<div class="proc ${t.status === "executando" ? "vivo" : ""}"><div class="proc-topo"><div class="proc-titulo">${statusHtml(t.status)}
      Correção de CM ID · roteiro #${t.roteiro} <small>início ${esc(t.inicio)} · ${t.feitos}/${t.total} linhas</small></div>
      <a class="btn btn-pequeno" href="${t.url}">Detalhes</a></div><div class="progresso"><div class="barra" style="width:${pct}%"></div></div></div>`;
  }

  async function tick() {
    let d;
    try { d = await (await fetch(url)).json(); } catch { return setTimeout(tick, 4000); }
    const vivos = d.grupos.filter(g => g.vivo);
    $("agora").textContent = d.agora;
    $("k-grupos").textContent = vivos.length;
    $("k-destinos").textContent = vivos.reduce((s, g) => s + g.destinos.length, 0);
    $("k-ops").textContent = d.grupos.reduce((s, g) => s + somaTotais(g), 0);
    $("k-manuais").textContent = d.execucoes.filter(j => j.status === "executando").length + d.cm.filter(t => t.status === "executando").length;
    $("p-grupos").innerHTML = d.grupos.length ? d.grupos.map(cardGrupo).join("")
      : `<div class="vazio-bloco">Nenhuma replicação automática ligada.<br><a class="btn btn-primario" href="${urlAutomatica}">＋ Ligar a primeira</a></div>`;
    $("p-execucoes").innerHTML = d.execucoes.length ? d.execucoes.map(cardExec).join("")
      : `<div class="vazio-bloco">Nenhuma execução manual nesta sessão.</div>`;
    $("p-cm").innerHTML = d.cm.length ? d.cm.map(cardCm).join("") : `<div class="vazio-bloco">Nenhuma correção de CM ID nesta sessão.</div>`;
    setTimeout(tick, 2000);
  }
  tick();
}

// ---------- Painel de um grupo de replicação automática
function acompanharMonitor(url) {
  const $ = id => document.getElementById(id);
  let filtro = "todos";
  const grupos = { todos: null, alteracoes: ["inserido", "retirado", "atualizado", "movido"], avisos: ["aviso"], erros: ["erro"] };
  document.querySelectorAll(".filtro-ev button").forEach(b => b.addEventListener("click", () => {
    filtro = b.dataset.f;
    document.querySelectorAll(".filtro-ev button").forEach(x => x.classList.toggle("ativo", x === b));
    aplicarFiltro();
  }));
  function aplicarFiltro() {
    document.querySelectorAll("#mon-eventos li[data-tipo]").forEach(li => {
      li.hidden = grupos[filtro] ? !grupos[filtro].includes(li.dataset.tipo) : false;
    });
  }
  async function tick() {
    let m;
    try { m = await (await fetch(url)).json(); } catch { return setTimeout(tick, 4000); }
    $("mon-status").outerHTML = statusHtml(m.status).replace("<span ", '<span id="mon-status" ');
    $("mon-versao").textContent = m.ultima_versao || "—";
    $("mon-verif").textContent = m.ultima_verificacao || "—";
    $("mon-ciclos").textContent = m.ciclos;
    const vivo = !["parado", "falhou"].includes(m.status);
    $("mon-proc").className = "proc " + (vivo ? "vivo" : "") + (m.status === "falhou" ? " falhou" : "");
    $("mon-diagrama").innerHTML = diagramaGrupo(m);
    $("mon-eventos").innerHTML = m.eventos.length ? m.eventos.map(ev => eventoHtml(ev)).join("") : `<li class="vazio">Aguardando…</li>`;
    aplicarFiltro();
    const bp = document.querySelector("#form-parar button");
    if (bp) bp.disabled = !vivo;
    if (vivo) setTimeout(tick, 2000);
  }
  tick();
}

// ---------- Setas do diagrama origem → destinos (uma ligação por destino, desenhada em SVG)
function desenharConectores() {
  const NS = "http://www.w3.org/2000/svg";
  const fase = -(performance.now() % 1200) + "ms";   // mantém a animação contínua entre atualizações
  document.querySelectorAll(".diagrama").forEach(dg => {
    const area = dg.querySelector(".conectores");
    const origem = dg.querySelector(".no-origem");
    const destinos = dg.querySelectorAll(".no-destinos .no-destino");
    if (!area || !origem || !destinos.length || !area.offsetWidth) return;
    const ra = area.getBoundingClientRect(), ro = origem.getBoundingClientRect();
    const w = ra.width, x0 = 0, y0 = ro.top + ro.height / 2 - ra.top, x1 = w - 7;
    const assinatura = [w, ra.height, y0, ...[...destinos].map(d => { const r = d.getBoundingClientRect(); return Math.round(r.top + r.height / 2 - ra.top); })].join(",");
    if (area.dataset.ass === assinatura && area.querySelector("svg")) return;
    area.dataset.ass = assinatura;
    const svg = document.createElementNS(NS, "svg");
    const el = (tag, at) => { const e = document.createElementNS(NS, tag); for (const k in at) e.setAttribute(k, at[k]); svg.appendChild(e); return e; };
    const caminhos = [...destinos].map(d => {
      const r = d.getBoundingClientRect(), y1 = r.top + r.height / 2 - ra.top, mx = w * 0.5;
      return { d: `M ${x0} ${y0} C ${mx} ${y0}, ${mx} ${y1}, ${x1} ${y1}`, y1 };
    });
    caminhos.forEach(c => el("path", { d: c.d, class: "lig" }));
    caminhos.forEach(c => { const f = el("path", { d: c.d, class: "lig-fluxo" }); f.style.animationDelay = fase; });
    caminhos.forEach(c => el("path", { d: `M ${w} ${c.y1} L ${w - 8} ${c.y1 - 5} L ${w - 8} ${c.y1 + 5} Z`, class: "ponta" }));
    el("circle", { cx: x0, cy: y0, r: 4, class: "base" });
    area.replaceChildren(svg);
  });
}
(function () {
  let pendente = false;
  const agendar = () => { if (!pendente) { pendente = true; requestAnimationFrame(() => { pendente = false; desenharConectores(); }); } };
  new MutationObserver(muts => { if (muts.some(m => !(m.target.closest && m.target.closest(".conectores")))) agendar(); })
    .observe(document.documentElement, { childList: true, subtree: true });
  window.addEventListener("resize", agendar);
  document.addEventListener("DOMContentLoaded", agendar);
  agendar();
})();
