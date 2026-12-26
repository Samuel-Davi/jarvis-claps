# Latência: espera do silêncio e os ~0,8 s não medidos

> **Para quem executa:** plano autocontido, um passo por vez, na ordem.
> Situação: **aguardando aprovação do Samuel**. Nenhum código foi escrito.

**Objetivo:** baixar o tempo entre o Samuel parar de falar e ouvir a resposta (hoje ~3,6 s), medindo
primeiro e mudando depois.

## O que já se sabe

Média dos 13 turnos com streaming (`⏱ turno`, `docs/revisoes/2026-12-18-streaming-true.txt`):

| Parte | Tempo | Origem |
|---|---|---|
| Espera do silêncio | 1,50 s | fixo: `[gravacao] silencio_s` |
| STT | 0,35 s | medido |
| LLM (1ª frase) | 0,92 s | medido |
| 1º áudio | 0,02 s | medido, com o rótulo "Piper" |
| **Não medido** | **0,81 s** (0,73 a 1,22) | ver abaixo |
| Total | 3,61 s | |

**Dos 0,81 s, 0,12 s é a constante `LATENCIA_PLAY_S`** (`audio/sintese.py`), somada em `t_som`. Sobram ~0,69 s.

**Causa provável dos ~0,69 s: a espera pela rede do Fish Audio.** Em `VozComReserva.falar`
(`audio/sintese.py`), `self.fish.abrir(limpo)` faz a conexão e espera os cabeçalhos da resposta antes de
`_tocar`, e o cronômetro (`t0`) só começa dentro de `_tocar`. O "Piper 1º áudio 0,00–0,03 s" combina com
isso: seria o Fish já com áudio pronto. É dedução pela leitura do código e pelos números; o Passo 1 confirma.

Outros custos no caminho, que devem ser pequenos: `pw-dump` em `fone_conectado` (~20 ms por chamada, em
`novo_interruptor`) e a espera por `mcp_voz.TRAVA_FALA`. Aparecem em "outros" no Passo 1.

## Regras que valem em todos os passos

- Não faça `git add`, commit nem push. Mostre o diff completo antes de aplicar.
- Não toque em `~/.openjarvis`, não instale nada, não use microfone real nem abra o Chrome.
- Nunca imprima falas, perfil, vocabulário, tokens ou chaves. Nos logs, só nomes e números.
- Os testes nunca chamam o Fish de verdade: use o `abrir` falso de `tests/test_voz_fish.py`.
- Testes são `unittest`: `sh scripts/testar.sh test_x.py` ou `sh scripts/testar.sh` (tudo, ~6 min). Lint: `ruff check .`.
- Ancore pelos nomes de função; as linhas mudam. Código em `src/jarvis_claps/`.

---

## Passo 1 — Medir o que falta (Gemini)

Só medição: nenhuma mudança no que o Jarvis fala nem em quando fala.

**Arquivos:** `audio/sintese.py`, `audio/microfone.py`, `sessao/sessao_voz.py`; testes em
`tests/test_voz_fish.py`, `tests/test_gravacao.py` e `tests/test_sessao_fluxo.py`.

**1.1 `VozComReserva.falar`:** guardar o tempo gasto com o Fish e quem falou.

```python
        limpo = limpar_para_fala(texto)
        espera: float | None = None  # tempo gasto com o Fish antes de haver som
        if limpo and self.fish.disponivel():
            t0 = time.monotonic()
            try:
                resp = self.fish.abrir(limpo)
            except voz_fish.SemFish:
                pass
            else:
                espera = time.monotonic() - t0
                interrompida = self.local._tocar(self.fish.blocos(resp), self.fish.taxa,
                                                 ao_nivel, parar)
                self.ultima_medida = {**self.local.ultima_medida,
                                      "motor": "Fish", "abertura_s": espera}
                if interrompida or self.ultima_medida["audio_s"] > 0:
                    return interrompida
                print("  ⚠ Fish Audio: resposta sem áudio; usando a voz local")
            espera = time.monotonic() - t0  # falhou: a tentativa também atrasou a fala
        interrompida = self.local.falar(texto, ao_nivel, parar)
        self.ultima_medida = self.local.ultima_medida
        if espera is not None and self.ultima_medida is not None:
            self.ultima_medida = {**self.ultima_medida, "abertura_s": espera}
        return interrompida
```

**1.2 `CapturaFala`:** a maior pausa no meio da fala, isto é, silêncio que terminou com a fala voltando.
É o número que diz até onde `silencio_s` pode cair sem cortar frases.

- Em `reiniciar`: `self.maior_pausa_s = 0.0`.
- Em `processar`, no último `if suave >= self.lim:` (com a fala já iniciada), **antes** de `self.ultimo_som = t`:
  `self.maior_pausa_s = max(self.maior_pausa_s, t - self.ultimo_som)`.
- Em `gravar_fala`, no `medidas.update(...)`: `maior_pausa_s=cap.maior_pausa_s`.

**1.3 `mostrar_turno`** (importar `LATENCIA_PLAY_S` de `audio.sintese`):

- Se houver `maior_pausa_s` em `medidas`, logo depois do silêncio: `maior pausa 0.42s`.
- Se houver `abertura_s` na fala: `Fish abriu em 0.68s`, antes do 1º áudio.
- Rótulo do 1º áudio: `f"{fala.get('motor', 'Piper')} 1º áudio ..."`.
- Antes do total, `outros X s` = total − silêncio − STT − LLM (a 1ª frase, se houver; senão `llm_s`; senão 0) −
  `abertura_s` − `primeiro_audio_s` − `LATENCIA_PLAY_S`. Só imprimir quando houver `primeiro_audio_s` e o
  resultado for ≥ 0: num turno "comando + pergunta", a 1ª fala sai antes do LLM e a conta não vale.

**1.4 Testes** (escreva antes, veja falhar):

| Arquivo | Teste | Verifica |
|---|---|---|
| `test_voz_fish.py` | `test_mede_abertura_do_fish` | `abrir` falso com `time.sleep(0.05)`: `abertura_s >= 0.05` e `motor == "Fish"` |
| `test_voz_fish.py` | `test_falha_do_fish_conta_na_abertura` | `abrir` dorme 0,05 s e dá 402: fala pelo local, com `abertura_s >= 0.05` e sem `motor`; na 2ª fala (Fish em pausa), sem `abertura_s` |
| `test_gravacao.py` | `test_maior_pausa_no_meio_da_fala` | `CapturaFala.processar` com `rms` e `t` dados: som, 0,5 s de silêncio, som, silêncio final: `maior_pausa_s` ≈ 0,5 (`delta=0.05`), sem contar o silêncio final |
| `test_sessao_fluxo.py` | `test_mostrar_turno_separa_fish_e_outros` | silêncio 1,5, STT 0,3, LLM 1ª frase 0,9, `abertura_s` 0,6, `primeiro_audio_s` 0,02, `t_parou` 10,0, `t_som` 13,5: a linha tem `Fish abriu em 0.60s`, `Fish 1º áudio 0.02s`, `outros 0.06s`, `total parou→falou 3.50s` |

`test_mostrar_turno_imprime_llm_1a_frase_no_streaming` deve continuar passando **sem alteração**.

**Pronto quando:** `test_voz_fish.py`, `test_gravacao.py`, `test_sessao_fluxo.py` e a suíte inteira passam (cole
as saídas), e `ruff check .` está limpo.

## Passo 2 — Coletar (Samuel; microfone real)

1. Reiniciar o serviço e usar o Jarvis normalmente com `-v`, incluindo frases longas e com pausa para
   pensar. Pelo menos 30 turnos.
2. Rodar uma vez, para saber quanto da espera é só abrir a conexão (não envia chave nem texto):
   `curl -s -o /dev/null -w 'dns %{time_namelookup} tcp %{time_connect} tls %{time_appconnect}\n' https://api.fish.audio/`
3. Passar ao Claude só os números das linhas `⏱ turno` e do `curl`.

## Passo 3 — Baixar `silencio_s` (config; vale para sessão, não para o "Jarvis")

Ganho direto: cada 0,1 s a menos aqui é 0,1 s a menos em todo turno.

- Valor: percentil 95 de `maior pausa` + 0,2 s, arredondado para cima a 0,1 s, com piso de 0,8 s e teto de
  1,5 s. Exemplo: p95 de 0,75 s → 1,0 s, ganho de 0,5 s.
- Mudar só `[gravacao] silencio_s` no `config.toml`. `[despertar] silencio_s` já é 0,8 e não muda.
- Rodar a suíte inteira com o novo valor: vários testes leem o `config.toml`. Se algum depender do 1,5, fixe
  o valor no teste, como já se fez com `streaming` em `rodar_sessao`.
- Risco: frase cortada numa pausa longa. O Samuel usa por um dia; mais de 1 corte em 20 falas → subir 0,2 s.

## Passo 4 — Reduzir a espera do Fish (só se o Passo 2 confirmar)

O Claude detalha este passo com os números. Caminhos, do mais barato ao mais caro:

| Se | Fazer |
|---|---|
| `Fish abriu` < 0,3 s | nada: a causa é outra; olhar "outros" |
| a conexão (`tls` do `curl`) for ≥ 0,15 s | abrir a conexão enquanto o STT e o LLM rodam e reaproveitá-la (`http.client`, biblioteca padrão); hoje cada fala abre uma nova |
| o resto (servidor gerando a voz) dominar | testar `[voz.fish] latencia = "low"`: só config, mas o Samuel precisa ouvir se a voz piora |
| ainda assim ≥ 0,5 s | decidir entre a voz do Fish e a velocidade do Piper |

**Pronto quando:** a média de `total parou→falou` cai pelo menos 0,5 s em 10 turnos comparáveis, sem o Samuel
notar frases cortadas nem piora na voz.

## Fora do escopo

- `max_frases` e o streaming do LLM: decisão do Samuel de 2026-12-26, ficam como estão.
- Rodar o STT antes de o silêncio terminar (esconderia ~0,35 s): só se os Passos 3 e 4 não bastarem.
- Trocar de modelo ou provedor de LLM (`docs/plans/2026-12-26-provedor-claude.md`).
