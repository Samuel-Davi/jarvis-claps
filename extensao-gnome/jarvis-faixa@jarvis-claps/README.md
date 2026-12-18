# Jarvis — faixa (extensão do GNOME Shell 50)

Pílula escura no topo central do monitor primário, acima de todas as janelas (também em
tela cheia), que mostra o estado do Jarvis: "Fale…" com barras de nível, "Pensando…",
a fala do Jarvis enquanto ele responde e, parado, o que está tocando (via `playerctl`).

- Só leitura: assina o SSE `http://127.0.0.1:8765/faixa` do `tela.py` (o `jarvis-claps`
  precisa de `[tela] ativo = true`). Sem cliques na v1: eles passam para a janela de baixo.
- Nada vai para log. O pedido do senhor só aparece com `[faixa] mostrar_pedido_s > 0`.
- Serviço fora do ar: a faixa some e reconecta a cada 3 s.

## Instalar

```bash
cp -r extensao-gnome/jarvis-faixa@jarvis-claps ~/.local/share/gnome-shell/extensions/
```

No Wayland o GNOME só enxerga extensões novas depois de sair e entrar na sessão. Depois:

```bash
gnome-extensions enable jarvis-faixa@jarvis-claps
```

Com a faixa funcionando, desligue a janela do Chrome da sessão: `[tela] abrir_janela = false`
no `config.toml` e `systemctl --user restart jarvis-claps`.

## Atualizar, depurar, remover

- Atualizar: copie a pasta de novo e saia/entre na sessão (o Shell guarda o código carregado).
- Erros da extensão: `journalctl --user -f -o cat /usr/bin/gnome-shell`.
- Desligar: `gnome-extensions disable jarvis-faixa@jarvis-claps`. Remover: apagar a pasta copiada.
