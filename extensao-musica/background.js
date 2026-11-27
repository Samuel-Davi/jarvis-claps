const BASE = "http://127.0.0.1:8767";
const VIDEO_ID_RE = /^[A-Za-z0-9_-]{11}$/;
const ALARM_NAME = "jarvis-musica-keepalive";
const CHAVE_SESSAO = "jarvis_sessao_id";

let ultimoSeq = 0;
let rodando = false;
let sessaoMemoria = null;

function gerarSessaoId() {
  return typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
    ? crypto.randomUUID()
    : `${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

async function obterSessaoId() {
  try {
    if (typeof chrome !== "undefined" && chrome.storage && chrome.storage.session) {
      const dados = await chrome.storage.session.get(CHAVE_SESSAO);
      if (dados && typeof dados[CHAVE_SESSAO] === "string" && dados[CHAVE_SESSAO].length >= 8) {
        return dados[CHAVE_SESSAO];
      }
      const novo = gerarSessaoId();
      await chrome.storage.session.set({ [CHAVE_SESSAO]: novo });
      return novo;
    }
  } catch {
    // Fallback em memória se chrome.storage.session falhar ou não estiver disponível.
  }
  if (!sessaoMemoria) sessaoMemoria = gerarSessaoId();
  return sessaoMemoria;
}

// Categorias padrão de 2º nível sob ccTLDs de 2 letras (ex.: .com.br, .co.uk, .co.in, .co.za, .com.cn).
const _SLD_CCTLDS = new Set([
  "com", "co", "org", "net", "gov", "edu", "ac", "mil", "gob", "jus", "leg",
  "or", "ne", "go", "gr", "ed", "lg", "ad", "in", "id", "nom", "ltd", "plc",
  "sch", "nhs", "mod", "nic", "res", "firm", "gen", "rec", "web", "info", "biz",
]);

// Hospedagens multi-tenant (cada subdomínio pertence a um dono diferente).
const _HOSPEDAGENS_PUBLICAS = new Set([
  "github.io", "gitlab.io", "blogspot.com", "vercel.app",
  "netlify.app", "pages.dev", "herokuapp.com", "web.app", "firebaseapp.com",
  "onrender.com", "workers.dev", "appspot.com", "fly.dev", "railway.app",
  "azurewebsites.net", "cloudfront.net", "wordpress.com", "tumblr.com",
]);

// Suítes em que subdomínios são aplicativos distintos (ex.: mail.google.com != docs.google.com).
const _DOMINIOS_SUB_EXATO = new Set(["google.com", "youtube.com"]);

function ehSufixoPublico(doisUlt) {
  if (_HOSPEDAGENS_PUBLICAS.has(doisUlt)) return true;
  const [sld, tld] = doisUlt.split(".");
  return Boolean(tld && /^[a-z]{2}$/.test(tld) && _SLD_CCTLDS.has(sld));
}

function ehIpOuLocal(host) {
  return (
    host === "localhost" ||
    host.includes(":") ||
    /^\d+(?:\.\d+)*$/.test(host)
  );
}

function normalizarAliasHost(host) {
  return host === "m.youtube.com" ? "youtube.com" : host;
}

function hostBase(url) {
  try {
    const h = new URL(url).hostname.toLowerCase().replace(/\.$/, "");
    return normalizarAliasHost(h.startsWith("www.") ? h.slice(4) : h);
  } catch {
    return "";
  }
}

function dominioSite(host) {
  if (!host || ehIpOuLocal(host)) return host;
  const partes = host.split(".").filter(Boolean);
  if (partes.length <= 2) return host;
  const doisUlt = partes.slice(-2).join(".");
  if (ehSufixoPublico(doisUlt) && partes.length >= 3) {
    return partes.slice(-3).join(".");
  }
  return doisUlt;
}

function hostCompativel(urlAtual, hostEsperado) {
  if (typeof hostEsperado !== "string" || !hostEsperado.trim()) return false;
  const esperadoBruto = hostEsperado.trim().toLowerCase().replace(/\.$/, "");
  const esperado = normalizarAliasHost(
    esperadoBruto.startsWith("www.") ? esperadoBruto.slice(4) : esperadoBruto
  );
  const atual = hostBase(urlAtual);
  if (!atual) return false;
  if (ehIpOuLocal(esperado) || ehIpOuLocal(atual) || ehSufixoPublico(esperado)) {
    return atual === esperado;
  }
  const domEsp = dominioSite(esperado);
  if (_DOMINIOS_SUB_EXATO.has(domEsp)) {
    return atual === esperado;
  }
  if (atual === esperado || atual.endsWith(`.${esperado}`)) {
    return true;
  }
  const domAtual = dominioSite(atual);
  return Boolean(domAtual && domAtual === domEsp);
}

function ordemExpirada(dados, agoraMs = Date.now()) {
  return typeof dados.expira_em === "number" && agoraMs / 1000 > dados.expira_em;
}

async function prepararTrocaSemAviso(tabId) {
  try {
    await chrome.scripting.executeScript({
      target: { tabId },
      world: "MAIN",
      func: () => {
        const v = document.querySelector("video");
        if (v && !v.paused) v.pause();
        window.onbeforeunload = null;
        window.addEventListener(
          "beforeunload",
          (e) => {
            e.stopImmediatePropagation();
          },
          { capture: true }
        );
      },
    });
    await esperar(80);
  } catch {
    // Aba descartada ou ainda carregando: não tem aviso de beforeunload.
  }
}

async function abrirNaMesmaAba(videoId, dados = {}) {
  if (!VIDEO_ID_RE.test(videoId)) return { ok: false };
  const url = `https://music.youtube.com/watch?v=${videoId}`;
  try {
    const abas = await chrome.tabs.query({ url: ["https://music.youtube.com/*"] });

    // Prioriza a aba que já está tocando (audible), depois a ativa, depois a primeira aberta.
    const alvo =
      abas.find((t) => t.audible) ||
      abas.find((t) => t.active) ||
      abas[0];

    if (alvo && typeof alvo.id === "number") {
      await prepararTrocaSemAviso(alvo.id);
      if (ordemExpirada(dados)) return { ok: false, expirada: true };
      await chrome.tabs.update(alvo.id, { url });
      return { ok: true, tab_id: alvo.id, criada: false };
    }
    if (ordemExpirada(dados)) return { ok: false, expirada: true };
    const criada = await chrome.tabs.create({ url });
    return { ok: true, tab_id: criada?.id ?? null, criada: true };
  } catch {
    return { ok: false };
  }
}

function urlHttpValida(url) {
  if (typeof url !== "string" || url.length === 0 || url.length > 2048) return false;
  try {
    const u = new URL(url);
    return u.protocol === "http:" || u.protocol === "https:";
  } catch {
    return false;
  }
}

async function abrirUrlNovaAba(url, dados = {}) {
  if (!urlHttpValida(url)) return { ok: false };
  if (ordemExpirada(dados)) return { ok: false, expirada: true };
  try {
    const criada = await chrome.tabs.create({ url });
    return { ok: true, tab_id: criada?.id ?? null, criada: true };
  } catch {
    return { ok: false };
  }
}

function normalizarListaAbas(dados) {
  if (Array.isArray(dados.abas)) {
    return dados.abas
      .filter((item) => item && Number.isInteger(item.id) && item.id > 0
        && typeof item.host === "string" && item.host.trim().length > 0)
      .map((item) => ({ id: item.id, host: item.host.trim() }));
  }
  return null;
}

async function verificarAbas(itens) {
  if (!Array.isArray(itens)) return { ok: false, ativas: [] };
  const ativas = [];
  for (const { id, host } of itens) {
    try {
      const tab = await chrome.tabs.get(id);
      const urlTab = tab?.url || tab?.pendingUrl || "";
      if (hostCompativel(urlTab, host)) {
        ativas.push(id);
      }
    } catch {
      // Aba já foi fechada manualmente pelo usuário.
    }
  }
  return { ok: true, ativas };
}

async function fecharAbas(itens) {
  if (!Array.isArray(itens)) return { ok: false, fechadas: 0, removidas: [] };
  let fechadas = 0;
  const removidas = [];
  for (const { id, host } of itens) {
    try {
      const tab = await chrome.tabs.get(id);
      const urlTab = tab?.url || tab?.pendingUrl || "";
      if (!hostCompativel(urlTab, host)) {
        // Usuário reaproveitou a aba para outro site: não fecha e tira do rastreamento.
        removidas.push(id);
        continue;
      }
      await chrome.tabs.remove(id);
      fechadas += 1;
      removidas.push(id);
    } catch {
      // Aba já não existia: remove do rastreamento do servidor.
      removidas.push(id);
    }
  }
  return { ok: fechadas > 0, fechadas, removidas };
}

async function executarOrdem(dados, agoraMs = Date.now()) {
  if (!dados || typeof dados !== "object") return { ok: false };
  if (ordemExpirada(dados, agoraMs)) {
    return { ok: false, expirada: true };
  }
  const acao = dados.acao || (typeof dados.video_id === "string" ? "musica" : "");
  if (acao === "musica" && typeof dados.video_id === "string") {
    return abrirNaMesmaAba(dados.video_id, dados);
  }
  if (acao === "abrir_url" && typeof dados.url === "string") {
    return abrirUrlNovaAba(dados.url, dados);
  }
  if (acao === "verificar_abas") {
    return verificarAbas(normalizarListaAbas(dados));
  }
  if (acao === "fechar_abas") {
    return fecharAbas(normalizarListaAbas(dados));
  }
  return { ok: false };
}

async function confirmar(seq, extra = {}) {
  try {
    const resp = await fetch(`${BASE}/ack`, {
      method: "POST",
      mode: "cors",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ seq, ...extra }),
    });
    return resp.status;
  } catch {
    // Se o servidor reiniciou, o próximo ciclo reconecta.
    return 0;
  }
}

async function processarOrdemConfirmada(dados) {
  if (ordemExpirada(dados)) return;
  const resultado = await executarOrdem(dados);
  const status = await confirmar(dados.seq, resultado);
  // 409 significa que o servidor já expirou e caiu no fallback (xdg-open): fecha a aba duplicada.
  if (status === 409 && resultado && resultado.criada === true && Number.isInteger(resultado.tab_id)) {
    try {
      await chrome.tabs.remove(resultado.tab_id);
    } catch {
      // Aba já fechada.
    }
  }
}

async function esperar(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function loop() {
  if (rodando) return;
  rodando = true;
  try {
    const sessaoId = await obterSessaoId();
    while (true) {
      try {
        const resp = await fetch(`${BASE}/esperar`, {
          method: "POST",
          cache: "no-store",
          mode: "cors",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ ultimo: ultimoSeq, sessao: sessaoId }),
        });
        if (resp.status === 200) {
          const dados = await resp.json();
          if (dados && typeof dados.seq === "number") {
            ultimoSeq = dados.seq;
            await processarOrdemConfirmada(dados);
          }
        } else if (resp.status === 503) {
          ultimoSeq = 0;
          await esperar(2000);
        } else if (resp.status !== 204) {
          if (resp.status === 403) {
            console.warn("[Jarvis] ponte recusou requisição (403)");
          }
          await esperar(2000);
        }
      } catch {
        // jarvis-claps parado ou reiniciando: zera seq e tenta de novo em 3 s.
        ultimoSeq = 0;
        await esperar(3000);
      }
    }
  } finally {
    rodando = false;
  }
}

function garantirAlarme() {
  chrome.alarms.create(ALARM_NAME, { periodInMinutes: 0.5 });
}

if (typeof chrome !== "undefined" && chrome.runtime && chrome.alarms) {
  chrome.runtime.onInstalled.addListener(() => {
    garantirAlarme();
    loop();
  });

  chrome.runtime.onStartup.addListener(() => {
    garantirAlarme();
    loop();
  });

  chrome.alarms.onAlarm.addListener((alarm) => {
    if (alarm.name === ALARM_NAME) loop();
  });

  garantirAlarme();
  loop();
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = {
    hostBase,
    dominioSite,
    hostCompativel,
    urlHttpValida,
    ordemExpirada,
    obterSessaoId,
    verificarAbas,
    fecharAbas,
    executarOrdem,
    processarOrdemConfirmada,
  };
}
