// Faixa do Jarvis no topo da tela (GNOME Shell 50, Wayland).
//
// Só leitura: assina o SSE http://127.0.0.1:8765/faixa do jarvis-claps (tela.py) e desenha
// uma pílula no topo central do monitor primário, acima de todas as janelas (inclusive em
// tela cheia), sem foco e sem receber cliques (eles passam para a janela de baixo).
// Nada é registrado em log: o texto da legenda e do pedido nunca sai da faixa.

import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Pango from 'gi://Pango';
import Soup from 'gi://Soup?version=3.0';
import St from 'gi://St';

import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const URL_FAIXA = 'http://127.0.0.1:8765/faixa';
const RECONEXAO_S = 3;
const TOCANDO_S = 5;            // consulta ao playerctl quando ociosa
const ENCERRADA_MS = 1500;      // "encerrada" fica visível este tempo antes de voltar a ociosa
const LARGURA_LEGENDA = 400;
const FATOR_BARRAS = [0.55, 0.85, 1.0, 0.85, 0.55];
const ANIMACAO_MS = 160;

class Faixa {
    constructor() {
        this._fontes = new Set();       // ids do GLib.timeout_add ativos
        this._cancel = new Gio.Cancellable();
        this._sessao = new Soup.Session({timeout: 30});
        this._estado = 'esperando';
        this._legendaId = -1;
        this._pedidoId = -1;
        this._pedido = '';
        this._tocando = '';
        this._semPlayerctl = false;
        this._legendaFonte = 0;
        this._pedidoFonte = 0;
        this._pontosFonte = 0;
        this._encerradaFonte = 0;
        this._vozFonte = 0;

        this._caixa = new St.BoxLayout({
            style_class: 'jarvis-faixa', orientation: Clutter.Orientation.VERTICAL,
            reactive: false, opacity: 0, visible: false,
        });
        const linha = new St.BoxLayout({style_class: 'jarvis-linha'});
        this._ponto = new St.Widget({style_class: 'jarvis-ponto', y_align: Clutter.ActorAlign.CENTER});
        this._rotulo = new St.Label({style_class: 'jarvis-rotulo', y_align: Clutter.ActorAlign.CENTER,
            x_expand: true});
        this._rotulo.clutter_text.ellipsize = Pango.EllipsizeMode.END;
        this._barras = new St.BoxLayout({style_class: 'jarvis-barras', y_align: Clutter.ActorAlign.CENTER});
        this._colunas = FATOR_BARRAS.map(() => {
            const b = new St.Widget({style_class: 'jarvis-barra', y_align: Clutter.ActorAlign.CENTER});
            this._barras.add_child(b);
            return b;
        });
        linha.add_child(this._ponto);
        linha.add_child(this._rotulo);
        linha.add_child(this._barras);
        this._legenda = new St.Label({style_class: 'jarvis-legenda', visible: false});
        this._legenda.clutter_text.line_wrap = true;
        this._legenda.clutter_text.ellipsize = Pango.EllipsizeMode.NONE;
        this._caixa.add_child(linha);
        this._caixa.add_child(this._legenda);

        // GNOME 50: sem affectsInputRegion; como a caixa não é reactive, o clique passa adiante.
        Main.layoutManager.addTopChrome(this._caixa, {affectsStruts: false, trackFullscreen: false});
        this._caixa.connectObject('notify::width', () => this._centralizar(), this);
        Main.layoutManager.connectObject('monitors-changed', () => this._centralizar(), this);

        this._mostrarOciosa();
        this._conectar();
        this._consultarTocando();
    }

    destroy() {
        this._cancel.cancel();
        for (const id of this._fontes)
            GLib.source_remove(id);
        this._fontes.clear();
        Main.layoutManager.disconnectObject(this);
        this._sessao.abort();
        Main.layoutManager.removeChrome(this._caixa);
        this._caixa.destroy();
    }

    // --- temporizadores --------------------------------------------------------

    _depois(ms, funcao) {
        const id = GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => {
            this._fontes.delete(id);
            funcao();
            return GLib.SOURCE_REMOVE;
        });
        this._fontes.add(id);
        return id;
    }

    _cancelar(id) {
        if (id && this._fontes.has(id)) {
            GLib.source_remove(id);
            this._fontes.delete(id);
        }
        return 0;
    }

    // --- SSE -------------------------------------------------------------------

    _conectar() {
        if (this._cancel.is_cancelled())
            return;
        const msg = Soup.Message.new('GET', URL_FAIXA);
        this._sessao.send_async(msg, GLib.PRIORITY_DEFAULT, this._cancel, (sessao, res) => {
            let corpo;
            try {
                corpo = sessao.send_finish(res);
            } catch {
                this._caiu();
                return;
            }
            if (msg.get_status() !== Soup.Status.OK) {
                this._caiu();
                return;
            }
            this._evento = 'message';
            this._dados = new Gio.DataInputStream({base_stream: corpo});
            this._lerLinha();
        });
    }

    _lerLinha() {
        this._dados.read_line_async(GLib.PRIORITY_DEFAULT, this._cancel, (dados, res) => {
            let linha;
            try {
                [linha] = dados.read_line_finish_utf8(res);
            } catch {
                this._caiu();
                return;
            }
            if (linha === null) {
                this._caiu();
                return;
            }
            if (linha.startsWith('event: '))
                this._evento = linha.slice(7);
            else if (linha.startsWith('data: '))
                this._receber(this._evento, linha.slice(6));
            else if (linha === '')
                this._evento = 'message';
            this._lerLinha();
        });
    }

    _caiu() {
        if (this._cancel.is_cancelled())
            return;
        this._dados = null;
        this._estado = 'fora';
        this._mostrarOciosa();
        this._depois(RECONEXAO_S * 1000, () => this._conectar());
    }

    _receber(evento, texto) {
        let d;
        try {
            d = JSON.parse(texto);
        } catch {
            return;
        }
        if (evento === 'nivel')
            this._nivel(d);
        else
            this._mudarEstado(d);
    }

    // --- estados -----------------------------------------------------------------

    _mudarEstado(d) {
        const anterior = this._estado;
        this._estado = d.estado;

        if (d.pedido && d.pedido_id !== this._pedidoId) {
            this._pedidoId = d.pedido_id;
            this._pedido = d.pedido;
            this._pedidoFonte = this._cancelar(this._pedidoFonte);
            this._pedidoFonte = this._depois(Math.max(1, d.pedido_s) * 1000, () => {
                this._pedidoFonte = 0;
                this._pedido = '';
                this._redesenhar();
            });
        } else if (!d.pedido) {
            this._pedido = '';
        }
        if (d.legenda && d.legenda_id !== this._legendaId) {
            this._legendaId = d.legenda_id;
            this._legenda.text = d.legenda;
            this._legendaFonte = this._cancelar(this._legendaFonte);
            this._legendaFonte = this._depois(Math.max(1, d.legenda_s) * 1000, () => {
                this._legendaFonte = 0;
                this._legenda.text = '';
                this._redesenhar();
            });
        } else if (!d.legenda) {
            this._legenda.text = '';
        }

        this._encerradaFonte = this._cancelar(this._encerradaFonte);
        if (d.estado === 'encerrada' && anterior !== 'encerrada') {
            this._encerradaFonte = this._depois(ENCERRADA_MS, () => {
                this._encerradaFonte = 0;
                this._estado = 'esperando';
                this._redesenhar();
            });
        }
        this._redesenhar();
    }

    _redesenhar() {
        const e = this._estado;
        if (e === 'esperando' || e === 'fora') {
            this._mostrarOciosa();
            return;
        }
        this._pararPontos();
        this._caixa.remove_style_class_name('ociosa');
        const rotulos = {
            ouvindo: 'Fale…',
            transcrevendo: this._pedido || '…',
            pensando: this._pedido || 'Pensando',
            falando: 'Jarvis',
            encerrada: 'Até logo',
        };
        this._rotulo.text = rotulos[e] ?? '';
        for (const nome of ['ouvindo', 'transcrevendo', 'pensando', 'falando', 'encerrada', 'tocando'])
            this._ponto.remove_style_class_name(nome);
        this._ponto.add_style_class_name(e);
        this._barras.visible = e === 'ouvindo' || e === 'falando';
        if (!this._barras.visible)
            this._nivel({v: 0});
        if (e === 'pensando' && !this._pedido)
            this._animarPontos();

        const comLegenda = e === 'falando' && this._legenda.text !== '';
        this._legenda.visible = comLegenda;
        this._legenda.width = comLegenda ? LARGURA_LEGENDA : -1;
        this._mostrar(true);
    }

    _mostrarOciosa() {
        this._pararPontos();
        this._legenda.visible = false;
        this._barras.visible = false;
        if (this._tocando && this._estado !== 'fora') {
            this._caixa.add_style_class_name('ociosa');
            this._ponto.set_style_class_name('jarvis-ponto tocando');
            this._rotulo.text = `♪  ${this._tocando}`;
            this._mostrar(true);
        } else {
            this._mostrar(false);
        }
    }

    _animarPontos() {
        let n = 0;
        const passo = () => {
            n = (n + 1) % 4;
            this._rotulo.text = `Pensando${'.'.repeat(n)}`;
            this._pontosFonte = this._depois(400, passo);
        };
        this._pontosFonte = this._depois(400, passo);
    }

    _pararPontos() {
        this._pontosFonte = this._cancelar(this._pontosFonte);
    }

    _nivel(d) {
        const v = Math.max(0, Math.min(1, Number(d.v) || 0));
        this._colunas.forEach((barra, i) => {
            const jitter = v > 0 ? 0.75 + Math.random() * 0.5 : 1;
            barra.height = Math.round(3 + 15 * v * FATOR_BARRAS[i] * jitter);
        });
        if (d.f === 'mic' && v > 0.35 && this._estado === 'ouvindo') {
            this._caixa.add_style_class_name('com-voz');
            this._vozFonte = this._cancelar(this._vozFonte);
            this._vozFonte = this._depois(300, () => {
                this._vozFonte = 0;
                this._caixa.remove_style_class_name('com-voz');
            });
        }
    }

    _mostrar(visivel) {
        this._caixa.remove_all_transitions();
        if (visivel) {
            this._caixa.show();
            this._centralizar();
            this._caixa.ease({opacity: 255, duration: ANIMACAO_MS,
                mode: Clutter.AnimationMode.EASE_OUT_QUAD});
        } else {
            this._caixa.ease({opacity: 0, duration: ANIMACAO_MS,
                mode: Clutter.AnimationMode.EASE_OUT_QUAD,
                onComplete: () => this._caixa.hide()});
        }
    }

    _centralizar() {
        const m = Main.layoutManager.primaryMonitor;
        if (!m)
            return;
        const topo = Main.panel?.height ?? 0;
        this._caixa.set_position(
            m.x + Math.floor((m.width - this._caixa.width) / 2), m.y + topo + 6);
    }

    // --- o que está tocando (MPRIS via playerctl, só quando ociosa) ---------------

    _consultarTocando() {
        if (this._cancel.is_cancelled() || this._semPlayerctl)
            return;
        let proc;
        try {
            proc = Gio.Subprocess.new(
                ['playerctl', 'metadata', '--format', '{{status}}\t{{title}}\t{{artist}}'],
                Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_SILENCE);
        } catch {
            this._semPlayerctl = true;  // playerctl ausente: a ociosa fica oculta
            return;
        }
        proc.communicate_utf8_async(null, this._cancel, (p, res) => {
            let saida = '';
            try {
                [, saida] = p.communicate_utf8_finish(res);
            } catch {
                return;
            }
            const [status, titulo, artista] = (saida ?? '').trim().split('\t');
            const novo = status === 'Playing' && titulo
                ? (artista ? `${titulo} – ${artista}` : titulo) : '';
            if (novo !== this._tocando) {
                this._tocando = novo;
                if (this._estado === 'esperando' || this._estado === 'fora')
                    this._mostrarOciosa();
            }
            this._depois(TOCANDO_S * 1000, () => this._consultarTocando());
        });
    }
}

export default class JarvisFaixa extends Extension {
    enable() {
        this._faixa = new Faixa();
    }

    disable() {
        this._faixa?.destroy();
        this._faixa = null;
    }
}
