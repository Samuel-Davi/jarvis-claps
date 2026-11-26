const BASE = "http://127.0.0.1:8767";
const VIDEO_ID_RE = /^[A-Za-z0-9_-]{11}$/;
const ALARM_NAME = "jarvis-musica-keepalive";

let ultimoSeq = 0;
let rodando = false;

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

async function abrirNaMesmaAba(videoId) {
  if (!VIDEO_ID_RE.test(videoId)) return false;
  const url = `https://music.youtube.com/watch?v=${videoId}`;
  const abas = await chrome.tabs.query({ url: ["https://music.youtube.com/*"] });

  // Prioriza a aba que já está tocando (audible), depois a ativa, depois a primeira aberta.
  const alvo =
    abas.find((t) => t.audible) ||
    abas.find((t) => t.active) ||
    abas[0];

  if (alvo && typeof alvo.id === "number") {
    await prepararTrocaSemAviso(alvo.id);
    await chrome.tabs.update(alvo.id, { url });
  } else {
    await chrome.tabs.create({ url });
  }
  return true;
}

async function confirmar(seq) {
  try {
    await fetch(`${BASE}/ack`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ seq }),
    });
  } catch {
    // Se o servidor reiniciou, o próximo ciclo reconecta.
  }
}

async function esperar(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function loop() {
  if (rodando) return;
  rodando = true;
  try {
    while (true) {
      try {
        const resp = await fetch(`${BASE}/esperar?ultimo=${ultimoSeq}`, { cache: "no-store" });
        if (resp.status === 200) {
          const dados = await resp.json();
          if (dados && typeof dados.seq === "number" && typeof dados.video_id === "string") {
            ultimoSeq = dados.seq;
            const ok = await abrirNaMesmaAba(dados.video_id);
            if (ok) await confirmar(dados.seq);
          }
        } else if (resp.status === 503) {
          ultimoSeq = 0;
          await esperar(2000);
        } else if (resp.status !== 204) {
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
