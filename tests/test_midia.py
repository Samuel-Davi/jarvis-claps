"""Controle de mídia via playerctl (midia.py), sem players reais nem microfone.

Rodar: .venv/bin/python -I -m unittest discover -s tests -p "test_midia.py" -v
"""

import copy
import json
import shutil
import subprocess
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
import warnings
from pathlib import Path
from unittest import mock

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from jarvis_claps.acoes import acoes  # noqa: E402
from jarvis_claps.acoes import midia  # noqa: E402
from jarvis_claps.sessao.regras import eh_encerramento, eh_parar  # noqa: E402
from test_sessao_fluxo import CFG, rodar_sessao  # noqa: E402


class TestIntencao(unittest.TestCase):
    def test_frases_por_acao(self):
        casos = {
            "pausar": (
                "pausa",
                "pausa a música",
                "Jarvis, pausa o vídeo, por favor",
                "pause a música aí",
                "para a música",
                "para de tocar",
                "dá pausa",
            ),
            "continuar": (
                "continua a música",
                "continua tocando",
                "despausa",
                "Jarvis, despausa o vídeo",
                "volta a tocar",
                "tira da pausa",
                "dá play",
                "pode dar play na música",
                "Pode dar play na música Jarvis",
                "play",
                "toca",
            ),
            "proxima": (
                "próxima",
                "próxima música",
                "Jarvis, pula essa",
                "pula a música",
                "troca de música",
            ),
            "anterior": (
                "música anterior",
                "volta a música",
                "volta a música anterior",
                "Jarvis, volta uma música, por favor",
                "faixa anterior",
            ),
            "tocando": (
                "o que está tocando?",
                "o que tá tocando agora?",
                "Jarvis, me diz o que está tocando",
                "que música é essa?",
                "qual o nome da música?",
            ),
        }
        for acao, frases in casos.items():
            for frase in frases:
                self.assertEqual(midia.intencao(frase), acao, frase)

    def test_negacoes_bloqueiam(self):
        for frase in (
            "não pausa a música",
            "nunca pausa o vídeo",
            "nem continua a música",
            "não pula essa",
            "Jarvis, não volta a música",
            "não me diz o que está tocando",
        ):
            self.assertIsNone(midia.intencao(frase), frase)

    def test_para_espera_e_pode_parar_nao_viram_midia(self):
        for frase in ("para", "Para!", "Jarvis, para", "espera", "espera aí"):
            self.assertIsNone(midia.intencao(frase), frase)
            self.assertTrue(eh_parar(frase), frase)
        self.assertIsNone(midia.intencao("pode parar"))
        self.assertTrue(eh_encerramento(CFG, "pode parar"))

    def test_frases_parecidas_nao_disparam(self):
        for frase in (
            "continua",
            "pode continuar",
            "pula",
            "toca uma música do Queen",
            "qual a próxima aula?",
            "como pausar a música no Linux?",
            "continua a explicação",
            "volta para palmas",
            "o que eu tenho hoje?",
            "abre o Spotify",
        ):
            self.assertIsNone(midia.intencao(frase), frase)


class TestExecutar(unittest.TestCase):
    def _res(self, returncode=0, stdout="", stderr=""):
        return subprocess.CompletedProcess(
            args=["/usr/bin/playerctl"], returncode=returncode, stdout=stdout, stderr=stderr
        )

    def test_acoes_basicas_sucesso(self):
        with (mock.patch.object(midia.shutil, "which", return_value="/usr/bin/playerctl"),
              mock.patch.object(midia.subprocess, "run", return_value=self._res()) as m_run):
            self.assertEqual(midia.executar("pausar"), "Pausado, senhor.")
            chamada = m_run.call_args
            self.assertEqual(chamada.args[0], ["/usr/bin/playerctl", "-a", "pause"])
            self.assertEqual(chamada.kwargs["timeout"], midia.TIMEOUT_S)
            self.assertEqual(chamada.kwargs["encoding"], "utf-8")
            self.assertEqual(chamada.kwargs["errors"], "replace")
            self.assertFalse(chamada.kwargs.get("shell", False))

        esperados = {
            "continuar": ("play", "Continuando, senhor."),
            "proxima": ("next", "Próxima, senhor."),
            "anterior": ("previous", "Voltando para a anterior, senhor."),
        }
        status_multi = self._res(stdout="spotify\tPaused\nchromium.instance12\tPlaying\n")
        with mock.patch.object(midia.shutil, "which", return_value="/usr/bin/playerctl"):
            for acao, (arg, fala) in esperados.items():
                with mock.patch.object(
                    midia.subprocess, "run", side_effect=[status_multi, self._res()]
                ) as m_run:
                    self.assertEqual(midia.executar(acao), fala)
                    # Escolhe o player que está Playing entre vários abertos.
                    self.assertEqual(
                        m_run.call_args_list[-1].args[0],
                        ["/usr/bin/playerctl", "-p", "chromium.instance12", arg],
                    )

    def test_continuar_escolhe_player_pausado_quando_nenhum_toca(self):
        status_pausado = self._res(stdout="vlc\tStopped\nspotify\tPaused\n")
        with (mock.patch.object(midia.shutil, "which", return_value="/usr/bin/playerctl"),
              mock.patch.object(
                  midia.subprocess, "run", side_effect=[status_pausado, self._res()]
              ) as m_run):
            self.assertEqual(midia.executar("continuar"), "Continuando, senhor.")
            self.assertEqual(
                m_run.call_args_list[-1].args[0],
                ["/usr/bin/playerctl", "-p", "spotify", "play"],
            )

    def test_tocando_metadados_e_multiplos_players(self):
        casos = [
            ("Playing\tPink Floyd — Time\n", "Está tocando Time, de Pink Floyd, senhor."),
            ("Paused\tQueen — Radio Ga Ga\nPlaying\t — Lofi Girl Radio\n",
             "Está tocando Lofi Girl Radio, senhor."),
            ("Paused\tQueen — \n", "Está tocando Queen, senhor."),
            ("Playing\t — \n", "Não consegui identificar o que está tocando, senhor."),
            ("", "Não consegui identificar o que está tocando, senhor."),
        ]
        with mock.patch.object(midia.shutil, "which", return_value="/usr/bin/playerctl"):
            for stdout, esperado in casos:
                with mock.patch.object(midia.subprocess, "run",
                                       return_value=self._res(stdout=stdout)) as m_run:
                    self.assertEqual(midia.executar("tocando"), esperado, stdout)
                    self.assertEqual(
                        m_run.call_args.args[0],
                        ["/usr/bin/playerctl", "-a", "metadata", "--format",
                         "{{status}}\t{{artist}} — {{title}}"],
                    )

    def test_sem_player_e_comando_recusado(self):
        r_sem = self._res(returncode=1, stderr="No players found\n")
        r_status = self._res(stdout="chromium\tPlaying\n")
        r_recusado = self._res(returncode=1, stderr="No player could handle this command\n")
        with mock.patch.object(midia.shutil, "which", return_value="/usr/bin/playerctl"):
            with mock.patch.object(midia.subprocess, "run", return_value=r_sem):
                self.assertEqual(midia.executar("pausar"), "Nenhum player aberto, senhor.")
                self.assertEqual(midia.executar("tocando"), "Nenhum player aberto, senhor.")
                self.assertEqual(midia.executar("proxima"), "Nenhum player aberto, senhor.")
            with mock.patch.object(midia.subprocess, "run", side_effect=[r_status, r_recusado]):
                self.assertEqual(midia.executar("anterior"), "O player não aceitou esse comando, senhor.")

    def test_timeout(self):
        with (mock.patch.object(midia.shutil, "which", return_value="/usr/bin/playerctl"),
              mock.patch.object(midia.subprocess, "run",
                                side_effect=subprocess.TimeoutExpired("playerctl", 2.0))):
            self.assertIn("não respondeu", midia.executar("pausar"))

    def test_playerctl_ausente(self):
        with mock.patch.object(midia.shutil, "which", return_value=None):
            self.assertIn("playerctl", midia.executar("pausar"))
        with (mock.patch.object(midia.shutil, "which", return_value="/usr/bin/playerctl"),
              mock.patch.object(midia.subprocess, "run", side_effect=FileNotFoundError)):
            self.assertIn("playerctl", midia.executar("pausar"))

    def test_acao_invalida(self):
        with self.assertRaises(ValueError):
            midia.executar("apagar")


class TestMidiaCompostoESessao(unittest.TestCase):
    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)
        self.cfg = copy.deepcopy(CFG)
        self.cfg["comandos"] = {
            "github": {"frases": ["abrir o github"], "cmd": ["true"],
                       "resposta": "Abrindo seu GitHub, senhor."}
        }

    def test_dividir_pedidos_com_midia(self):
        self.assertEqual(
            acoes.dividir_pedidos("pausa a música e abre o GitHub"),
            ["pausa a música", "abre o GitHub"],
        )
        self.assertEqual(
            acoes.dividir_pedidos("abre o GitHub e pausa a música"),
            ["abre o GitHub", "pausa a música"],
        )
        self.assertEqual(
            acoes.dividir_pedidos("abre o GitHub e próxima música"),
            ["abre o GitHub", "próxima música"],
        )
        self.assertEqual(
            acoes.dividir_pedidos("abre o GitHub e continua a música"),
            ["abre o GitHub", "continua a música"],
        )
        self.assertEqual(
            acoes.dividir_pedidos("abre o GitHub e toca"),
            ["abre o GitHub", "toca"],
        )
        self.assertEqual(
            acoes.dividir_pedidos("pesquisa receita e continua"),
            ["pesquisa receita e continua"],
        )
        self.assertEqual(
            acoes.dividir_pedidos("pesquisa como pausar e despausar a música"),
            ["pesquisa como pausar e despausar a música"],
        )
        self.assertEqual(
            acoes.dividir_pedidos("pesquisa como pausa e despausa a música"),
            ["pesquisa como pausa e despausa a música"],
        )

    def test_midia_na_sessao_sem_llm_e_composto(self):
        chamadas = []

        def executar_falso(acao):
            chamadas.append(acao)
            return "Pausado, senhor." if acao == "pausar" else "Está tocando Time, de Pink Floyd, senhor."

        with mock.patch.object(midia, "executar", side_effect=executar_falso):
            saida, executados, ao_llm = rodar_sessao(
                self.cfg, ["pausa a música e abre o GitHub", "o que está tocando?", "tchau"]
            )
        self.assertEqual(chamadas, ["pausar", "tocando"])
        self.assertEqual(ao_llm, [])
        self.assertEqual([c.nome for c in executados], ["github"])
        categorias = [l.strip() for l in saida.splitlines() if l.strip().startswith("turno:")]
        self.assertEqual(
            categorias,
            ["turno: midia pausar", "turno: comando github", "turno: midia tocando", "turno: encerra"],
        )
        self.assertIn("Jarvis: Pausado, senhor. Abrindo seu GitHub, senhor.", saida)
        # Título da música (midia tocando) é privado e não entra no log.
        self.assertNotIn("Pink Floyd", saida)


class TestTocarMusicaEspecifica(unittest.TestCase):
    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)
        self.cfg = copy.deepcopy(CFG)
        self.cfg["pesquisa"]["cmd"] = ["true"]  # nunca abre Chrome no teste

    def test_pedido_tocar_reconhece_formatos(self):
        casos = {
            "toca Bohemian Rhapsody": "Bohemian Rhapsody",
            "Jarvis, toca a música Time do Pink Floyd, por favor": "Time do Pink Floyd",
            "toca uma música do Queen": "uma música do Queen",
            "toca Não Quero Dinheiro do Tim Maia": "Não Quero Dinheiro do Tim Maia",
            "coloca lofi hip hop pra tocar": "lofi hip hop",
            "bota a música Evidências para tocar, Jarvis": "Evidências",
            "bota pra tocar jazz instrumental no YouTube Music": "jazz instrumental",
            "coloca a música Garota de Ipanema": "Garota de Ipanema",
        }
        for frase, esperado in casos.items():
            self.assertEqual(midia.pedido_tocar(frase), esperado, frase)

    def test_pedido_tocar_nao_dispara_em_falsos_positivos(self):
        for frase in (
            "toca",
            "toca a música",
            "pode dar play na música",
            "não toca Bohemian Rhapsody",
            "Jarvis, nunca toque isso",
            "coloca o volume em 50",
            "bota no mudo",
            "como tocar violão?",
            "o que está tocando?",
            "toca em frente",
            "coloca pra tocar, por favor",
            "coloca em pausa",
        ):
            self.assertIsNone(midia.pedido_tocar(frase), frase)

    def test_tocar_musica_yt_dlp_sucesso_e_erros(self):
        ok = subprocess.CompletedProcess(args=["yt-dlp"], returncode=0, stdout="fJ9rUzIMcZQ\n", stderr="")
        executados = []
        with (mock.patch.object(midia, "_achar_yt_dlp", return_value="/home/u/.local/bin/yt-dlp"),
              mock.patch.object(midia.subprocess, "run", return_value=ok) as m_run):
            fala = midia.tocar_musica(self.cfg, "Bohemian Rhapsody", executados.append)
        self.assertEqual(fala, "Tocando Bohemian Rhapsody, senhor.")
        self.assertEqual(
            m_run.call_args.args[0],
            ["/home/u/.local/bin/yt-dlp", "--flat-playlist", "--no-warnings",
             "--print", "id", "--", "ytsearch1:Bohemian Rhapsody"],
        )
        self.assertEqual(
            executados[0].argv,
            ("true", "https://music.youtube.com/watch?v=fJ9rUzIMcZQ"),
        )

        # ID inválido é recusado (nunca abre URL arbitrária)
        invalido = subprocess.CompletedProcess(args=["yt-dlp"], returncode=0, stdout="http://evil.com\n", stderr="")
        executados.clear()
        with (mock.patch.object(midia, "_achar_yt_dlp", return_value="/usr/bin/yt-dlp"),
              mock.patch.object(midia.subprocess, "run", return_value=invalido)):
            self.assertIn("Não encontrei", midia.tocar_musica(self.cfg, "x", executados.append))
        self.assertEqual(executados, [])

        # Timeout e yt-dlp ausente
        with (mock.patch.object(midia, "_achar_yt_dlp", return_value="/usr/bin/yt-dlp"),
              mock.patch.object(midia.subprocess, "run",
                                side_effect=subprocess.TimeoutExpired("yt-dlp", 8.0))):
            self.assertIn("demorou", midia.tocar_musica(self.cfg, "x", executados.append))
        with mock.patch.object(midia, "_achar_yt_dlp", return_value=None):
            self.assertIn("yt-dlp", midia.tocar_musica(self.cfg, "x", executados.append))

    def test_tocar_musica_na_sessao_privado_no_log(self):
        ok = subprocess.CompletedProcess(args=["yt-dlp"], returncode=0, stdout="fJ9rUzIMcZQ\n", stderr="")
        with (mock.patch.object(midia, "_achar_yt_dlp", return_value="/usr/bin/yt-dlp"),
              mock.patch.object(midia.subprocess, "run", return_value=ok)):
            saida, executados, ao_llm = rodar_sessao(
                self.cfg, ["toca Bohemian Rhapsody", "tchau"]
            )
        self.assertEqual(ao_llm, [])
        self.assertEqual([c.argv for c in executados],
                         [("true", "https://music.youtube.com/watch?v=fJ9rUzIMcZQ")])
        self.assertIn("turno: midia tocar", saida)
        self.assertNotIn("Jarvis: Tocando Bohemian Rhapsody", saida)


class TestVolumeMusica(unittest.TestCase):
    def _pw_dump(self, *streams):
        objs = [
            {
                "id": nid,
                "info": {
                    "state": state,
                    "props": {
                        "media.class": "Stream/Output/Audio",
                        "application.name": app,
                        "application.process.binary": binary,
                        "node.name": app,
                    },
                },
            }
            for nid, state, app, binary in streams
        ]
        return subprocess.CompletedProcess(
            args=["pw-dump"], returncode=0, stdout=json.dumps(objs), stderr=""
        )

    def test_pedido_volume_reconhece_apenas_midia(self):
        casos = {
            "aumenta o volume da música": ("aumentar", None, None),
            "Jarvis, sobe a música, por favor": ("aumentar", None, None),
            "abaixa a música": ("diminuir", None, None),
            "diminui o volume do YouTube Music": ("diminuir", None, None),
            "volume da música em 40%": ("definir", 40, None),
            "coloca o volume da música em quarenta por cento": ("definir", 40, None),
            "abaixa o volume do Spotify para 25%": ("definir", 25, "spotify"),
            "deixa o Chrome em 30%": ("definir", 30, "chrome"),
            "muta a música": ("mudo", None, None),
            "coloca o YouTube Music no mudo": ("mudo", None, None),
            "desmuta a música": ("tirar_mudo", None, None),
            "tira a música do mudo": ("tirar_mudo", None, None),
            "qual o volume da música?": ("consultar", None, None),
            "quanto está o volume do Spotify?": ("consultar", None, "spotify"),
        }
        for frase, esperado in casos.items():
            self.assertEqual(midia.pedido_volume(frase), esperado, frase)

    def test_volume_do_sistema_e_negacoes_nao_viram_volume_midia(self):
        for frase in (
            "aumenta o volume",
            "diminui o volume para 20%",
            "coloca o volume em 50%",
            "muta",
            "coloca no mudo",
            "quanto está o volume?",
            "tá muito alto esse som",
            "não abaixa a música",
            "nunca muta o Spotify",
            "toca a música",
            "coloca Bohemian Rhapsody pra tocar",
            "como aumenta o volume da música?",
        ):
            self.assertIsNone(midia.pedido_volume(frase), frase)

    def test_executar_volume_usa_stream_id_e_ignora_voz_do_jarvis(self):
        dump = self._pw_dump(
            (74, "running", "pw-play", "pw-play"),  # voz do Jarvis: ignorar
            (85, "running", "Google Chrome", "chrome"),
            (92, "idle", "Spotify", "spotify"),
        )
        chamadas_wpctl = []

        def wpctl_falso(*args):
            chamadas_wpctl.append(args)
            return "Volume: 0.70\n" if args[0] == "get-volume" else ""

        with (mock.patch.object(midia.shutil, "which", return_value="/usr/bin/pw-dump"),
              mock.patch.object(midia, "_rodar", return_value=dump),
              mock.patch.object(midia, "_player_ativo_hint", return_value="chrome"),
              mock.patch.object(midia, "_wpctl", side_effect=wpctl_falso)):
            self.assertEqual(midia.executar_volume("diminuir"), "Volume da música em 60 por cento, senhor.")
            self.assertEqual(midia.executar_volume("definir", 150),
                             "O limite da música é 100 por cento. Volume da música em 100 por cento, senhor.")
            self.assertEqual(midia.executar_volume("mudo"), "Música no mudo, senhor.")
            self.assertEqual(midia.executar_volume("tirar_mudo"), "Som da música ligado, senhor.")
            self.assertEqual(midia.executar_volume("consultar"),
                             "O volume da música está em 70 por cento, senhor.")
            # Com dica específica ("spotify"), mexe no nó 92, não no Chrome (85)
            self.assertEqual(midia.executar_volume("definir", 30, "spotify"),
                             "Volume da música em 30 por cento, senhor.")

        self.assertIn(("set-volume", "85", "0.60"), chamadas_wpctl)
        self.assertIn(("set-volume", "85", "1.00"), chamadas_wpctl)
        self.assertIn(("set-mute", "85", "1"), chamadas_wpctl)
        self.assertIn(("set-volume", "92", "0.30"), chamadas_wpctl)
        # Nunca toca no volume geral do sistema
        for args in chamadas_wpctl:
            self.assertNotIn("@DEFAULT_AUDIO_SINK@", args)

    def test_executar_volume_sem_stream_ou_app_ausente(self):
        vazio = self._pw_dump((74, "running", "pw-play", "pw-play"))
        with (mock.patch.object(midia.shutil, "which", return_value="/usr/bin/pw-dump"),
              mock.patch.object(midia, "_rodar", return_value=vazio),
              mock.patch.object(midia, "_player_ativo_hint", return_value=None)):
            self.assertEqual(midia.executar_volume("aumentar"), "Nenhum player com áudio ativo, senhor.")
            self.assertEqual(midia.executar_volume("definir", 50, "spotify"),
                             "Não encontrei o áudio do spotify aberto, senhor.")

    def test_volume_musica_na_sessao_e_composto(self):
        cfg = copy.deepcopy(CFG)
        cfg["comandos"] = {
            "vscode": {"frases": ["abrir o vs code"], "cmd": ["true"],
                       "resposta": "Abrindo o VS Code, senhor."}
        }
        with mock.patch.object(midia, "executar_volume", return_value="Volume da música em 40 por cento, senhor.") as m_vol:
            saida, executados, ao_llm = rodar_sessao(
                cfg, ["abre o VS Code e abaixa a música", "volume da música em 40%", "aumenta o volume", "tchau"]
            )
        # "aumenta o volume" (sistema) segue para o LLM; os de música ficam locais
        self.assertEqual(ao_llm, ["aumenta o volume"])
        self.assertEqual([c.nome for c in executados], ["vscode"])
        self.assertEqual(m_vol.call_args_list, [
            mock.call("diminuir", None, None),
            mock.call("definir", 40, None),
        ])
        self.assertIn("turno: midia volume diminuir", saida)
        self.assertIn("turno: midia volume definir", saida)


class TestPonteMusica(unittest.TestCase):
    def setUp(self):
        self.ponte = midia.PonteMusica(porta=0, espera_poll_s=2.0, espera_ack_s=1.0)
        self.ponte.iniciar()
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.base = f"http://127.0.0.1:{self.ponte.porta}"
        self.origem_ok = f"chrome-extension://{midia.EXTENSAO_ID}"

    def tearDown(self):
        self.ponte.parar()

    def _req(self, caminho: str, *, metodo: str = "GET", dados: bytes | None = None,
             origin: str | None = ..., content_type: str | None = None,
             host: str | None = None) -> urllib.request.Request:
        headers: dict[str, str] = {}
        if origin is ...:
            headers["Origin"] = self.origem_ok
        elif origin is not None:
            headers["Origin"] = origin
        if content_type is not None:
            headers["Content-Type"] = content_type
        if host is not None:
            headers["Host"] = host
        return urllib.request.Request(f"{self.base}{caminho}", data=dados, headers=headers, method=metodo)

    def test_chave_manifest_bate_com_extensao_id(self):
        import base64
        import hashlib

        manifest = json.loads((PASTA / "extensao-musica" / "manifest.json").read_text(encoding="utf-8"))
        pub_der = base64.b64decode(manifest["key"])
        digest = hashlib.sha256(pub_der).hexdigest()[:32]
        calculado = "".join(chr(ord("a") + int(c, 16)) for c in digest)
        self.assertEqual(calculado, midia.EXTENSAO_ID)
        self.assertIn("storage", manifest["permissions"])

    def test_sem_extensao_retorna_false_rapido_e_usa_fallback(self):
        t0 = time.monotonic()
        self.assertFalse(self.ponte.abrir("fJ9rUzIMcZQ"))
        self.assertLess(time.monotonic() - t0, 0.3)

        cfg = copy.deepcopy(CFG)
        cfg["pesquisa"]["cmd"] = ["true"]
        ok = subprocess.CompletedProcess(args=["yt-dlp"], returncode=0, stdout="fJ9rUzIMcZQ\n", stderr="")
        executados = []
        with (mock.patch.object(midia, "_achar_yt_dlp", return_value="/usr/bin/yt-dlp"),
              mock.patch.object(midia.subprocess, "run", return_value=ok)):
            fala = midia.tocar_musica(cfg, "Bohemian Rhapsody", executados.append, ponte=self.ponte)
        self.assertEqual(fala, "Tocando Bohemian Rhapsody, senhor.")
        self.assertEqual(len(executados), 1)

    def test_com_extensao_conectada_reutiliza_aba_sem_abrir_chrome(self):
        recebidos = []
        ouvindo = threading.Event()

        def extensao_falsa():
            req = self._req("/esperar?ultimo=0&sessao=sessao-teste-001")
            ouvindo.set()
            with self.opener.open(req, timeout=3) as resp:
                dados = json.loads(resp.read().decode("utf-8"))
                recebidos.append(dados)
            ack = self._req(
                "/ack",
                metodo="POST",
                dados=json.dumps({"seq": dados["seq"], "ok": True}).encode("utf-8"),
                content_type="application/json",
            )
            with self.opener.open(ack, timeout=3) as resp:
                self.assertEqual(resp.status, 200)

        t = threading.Thread(target=extensao_falsa, daemon=True)
        t.start()
        ouvindo.wait(1.0)
        for _ in range(50):
            with self.opener.open(self._req("/health"), timeout=2) as r:
                if json.loads(r.read().decode("utf-8"))["ouvintes"] >= 1:
                    break
            time.sleep(0.02)

        cfg = copy.deepcopy(CFG)
        cfg["pesquisa"]["cmd"] = ["true"]
        ok = subprocess.CompletedProcess(args=["yt-dlp"], returncode=0, stdout="fJ9rUzIMcZQ\n", stderr="")
        executados = []
        with (mock.patch.object(midia, "_achar_yt_dlp", return_value="/usr/bin/yt-dlp"),
              mock.patch.object(midia.subprocess, "run", return_value=ok)):
            fala = midia.tocar_musica(cfg, "Bohemian Rhapsody", executados.append, ponte=self.ponte)
        t.join(timeout=3)
        self.assertEqual(fala, "Tocando Bohemian Rhapsody, senhor.")
        self.assertEqual(executados, [])  # não abriu nova aba via Chrome CLI
        self.assertEqual(len(recebidos), 1)
        self.assertEqual(recebidos[0]["video_id"], "fJ9rUzIMcZQ")
        self.assertEqual(recebidos[0]["url"], "https://music.youtube.com/watch?v=fJ9rUzIMcZQ")
        self.assertIn("expira_em", recebidos[0])

    def test_seguranca_host_origin_content_type_e_ack_forjado(self):
        # 1) Sem Origin -> 403
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.opener.open(self._req("/health", origin=None), timeout=2)
        self.assertEqual(ctx.exception.code, 403)

        # 2) Origin de site web ou de outra extensão -> 403
        for orig in ("https://site-malicioso.exemplo", "chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"):
            with self.assertRaises(urllib.error.HTTPError, msg=orig) as ctx:
                self.opener.open(self._req("/health", origin=orig), timeout=2)
            self.assertEqual(ctx.exception.code, 403)

        # 3) DNS rebinding (Host diferente de 127.0.0.1:<porta>/localhost:<porta>) -> 403
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.opener.open(self._req("/health", host="evil.com"), timeout=2)
        self.assertEqual(ctx.exception.code, 403)

        # 4) Preflight OPTIONS autorizado retorna CORS só para a extensão fixa
        with self.opener.open(self._req("/ack", metodo="OPTIONS"), timeout=2) as resp:
            self.assertEqual(resp.status, 204)
            self.assertEqual(resp.headers.get("Access-Control-Allow-Origin"), self.origem_ok)

        # 5) POST /ack sem Content-Type: application/json -> 415
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.opener.open(
                self._req("/ack", metodo="POST", dados=b'{"seq":1}', content_type="text/plain"),
                timeout=2,
            )
        self.assertEqual(ctx.exception.code, 415)

        # 6) POST /ack forjado sem ordem pendente -> 409 e não registra tab_id
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.opener.open(
                self._req(
                    "/ack",
                    metodo="POST",
                    dados=json.dumps({"seq": 1, "ok": True, "tab_id": 777}).encode("utf-8"),
                    content_type="application/json",
                ),
                timeout=2,
            )
        self.assertEqual(ctx.exception.code, 409)
        self.assertEqual(self.ponte._candidatas("_todas"), [])

        # 7) video_id e URLs inválidas levantam ValueError
        with self.assertRaises(ValueError):
            self.ponte.abrir("https://evil.com")
        for url_ruim in (
            "javascript:alert(1)",
            "file:///etc/passwd",
            "chrome://extensions",
            "https://exemplo.com/a b",
            "",
        ):
            with self.assertRaises(ValueError, msg=url_ruim):
                self.ponte.abrir_url(url_ruim)

    def test_ordem_expirada_nao_e_entregue_a_poll_atrasado(self):
        ponte = midia.PonteMusica(porta=0, espera_poll_s=0.3, espera_ack_s=0.15)
        ponte.iniciar()
        try:
            base = f"http://127.0.0.1:{ponte.porta}"
            # Simula ouvinte conectado que recebe a ordem mas NÃO devolve ack (service worker travado)
            recebida = threading.Event()

            def ouvinte_mudo():
                req = urllib.request.Request(
                    f"{base}/esperar?ultimo=0&sessao=sessao-lenta-01",
                    headers={"Origin": self.origem_ok},
                )
                with self.opener.open(req, timeout=2) as resp:
                    resp.read()
                    recebida.set()

            t = threading.Thread(target=ouvinte_mudo, daemon=True)
            t.start()
            for _ in range(50):
                if ponte.conectada():
                    break
                time.sleep(0.01)

            # abrir_url expira sem ack -> retorna False e LIMPA _ordem/_seq_pendente
            self.assertFalse(ponte.abrir_url("https://github.com/u", chave="github"))
            t.join(timeout=2)
            self.assertIsNone(ponte._ordem)
            self.assertIsNone(ponte._seq_pendente)

            # Poll atrasado com ultimo=0 NÃO recebe a ordem expirada (retorna 204)
            req_atrasado = urllib.request.Request(
                f"{base}/esperar?ultimo=0&sessao=sessao-lenta-01",
                headers={"Origin": self.origem_ok},
            )
            with self.opener.open(req_atrasado, timeout=2) as resp:
                self.assertEqual(resp.status, 204)
        finally:
            ponte.parar()

    def test_abrir_verificar_host_e_fechar_abas_pela_ponte(self):
        abas_abertas: dict[int, str] = {}
        prox_id = [100]
        parar_ext = threading.Event()

        def host_ok(url_atual: str, host_esp: str) -> bool:
            if not host_esp:
                return True
            h = midia._host_base(url_atual)
            return h == host_esp or h.endswith(f".{host_esp}")

        def extensao_loop():
            ultimo = 0
            while not parar_ext.is_set():
                req = self._req(
                    "/esperar",
                    metodo="POST",
                    dados=json.dumps({"ultimo": ultimo, "sessao": "sessao-principal-1"}).encode("utf-8"),
                    content_type="application/json",
                )
                try:
                    with self.opener.open(req, timeout=3) as resp:
                        if resp.status != 200:
                            continue
                        dados = json.loads(resp.read().decode("utf-8"))
                except (urllib.error.URLError, OSError):
                    break
                ultimo = dados["seq"]
                acao = dados.get("acao")
                extra: dict = {"ok": True}
                if acao == "abrir_url":
                    prox_id[0] += 1
                    abas_abertas[prox_id[0]] = dados["url"]
                    extra = {"ok": True, "tab_id": prox_id[0], "criada": True}
                elif acao == "verificar_abas":
                    extra = {
                        "ok": True,
                        "ativas": [
                            it["id"] for it in dados["abas"]
                            if it["id"] in abas_abertas and host_ok(abas_abertas[it["id"]], it["host"])
                        ],
                    }
                elif acao == "fechar_abas":
                    fechadas = 0
                    removidas = []
                    for it in dados["abas"]:
                        tid = it["id"]
                        if tid in abas_abertas and host_ok(abas_abertas[tid], it["host"]):
                            del abas_abertas[tid]
                            fechadas += 1
                        removidas.append(tid)
                    extra = {"ok": fechadas > 0, "fechadas": fechadas, "removidas": removidas}
                ack = self._req(
                    "/ack",
                    metodo="POST",
                    dados=json.dumps({"seq": ultimo, **extra}).encode("utf-8"),
                    content_type="application/json",
                )
                with self.opener.open(ack, timeout=3):
                    pass

        t = threading.Thread(target=extensao_loop, daemon=True)
        t.start()
        try:
            for _ in range(50):
                if self.ponte.conectada():
                    break
                time.sleep(0.02)
            self.assertTrue(self.ponte.conectada())

            self.assertTrue(self.ponte.abrir_url("https://github.com/u", chave="github", rotulo="seu GitHub"))
            self.assertTrue(self.ponte.abrir_url("https://www.netflix.com", chave="netflix", rotulo="a Netflix"))
            self.assertTrue(self.ponte.abrir_url("https://www.google.com/search?q=x", chave="pesquisa", rotulo="a pesquisa"))
            self.assertEqual(sorted(abas_abertas), [101, 102, 103])

            # Usuário reaproveitou a aba 101 (GitHub) para outro site -> NÃO fecha nem lista como ativa!
            abas_abertas[101] = "https://mail.google.com/mail/u/0/"
            self.assertEqual(self.ponte.abas_ativas("github"), [])
            self.assertIn(101, abas_abertas)

            # Usuário fechou a 103 manualmente: _ultima pula para 102 com rótulo real "a Netflix"
            del abas_abertas[103]
            self.assertEqual(self.ponte.abas_ativas("pesquisa"), [])
            self.assertEqual(self.ponte.abas_ativas("_ultima"), [(102, "a Netflix")])
            self.assertTrue(self.ponte.fechar_abas_ids([102]))
            self.assertEqual(list(abas_abertas), [101])  # aba reaproveitada ficou intocada
            self.assertEqual(self.ponte.abas_ativas("_todas"), [])
        finally:
            parar_ext.set()
            self.ponte.parar()
            t.join(timeout=3)
            self.ponte = midia.PonteMusica(porta=0, espera_poll_s=0.5, espera_ack_s=0.5)
            self.ponte.iniciar()

    def test_sessao_nova_limpa_abas_e_broken_pipe_silencioso(self):
        import socket

        # Primeira sessão registra uma aba; novo poll da MESMA sessão mantém o registro.
        def poll(sessao: str):
            try:
                with self.opener.open(self._req(f"/esperar?ultimo=0&sessao={sessao}"), timeout=3) as r:
                    r.read()
            except (urllib.error.URLError, OSError):
                pass

        p1 = midia.PonteMusica(porta=0, espera_poll_s=0.15, espera_ack_s=0.5)
        p1.iniciar()
        try:
            self.ponte.parar()
            self.ponte = p1
            self.base = f"http://127.0.0.1:{p1.porta}"

            poll("sessao-aaaa1111")
            p1._registrar_aba("github", 55, "github.com", "seu GitHub")
            poll("sessao-aaaa1111")  # service worker acordou na mesma sessão do Chrome
            self.assertEqual([t[0] for t in p1._candidatas("github")], [55])

            poll("sessao-bbbb2222")  # Chrome reiniciou -> nova sessão em chrome.storage.session
            self.assertEqual(p1._candidatas("github"), [])

            # Cliente desconecta abruptamente durante /esperar: shutdown não levanta BrokenPipeError
            sock = socket.create_connection(("127.0.0.1", p1.porta), timeout=2)
            sock.sendall(
                f"GET /esperar?ultimo=0&sessao=sessao-bbbb2222 HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{p1.porta}\r\n"
                f"Origin: {self.origem_ok}\r\n\r\n".encode("ascii")
            )
            time.sleep(0.05)
            sock.close()
        finally:
            p1.parar()
            self.ponte = midia.PonteMusica(porta=0, espera_poll_s=0.5, espera_ack_s=0.5)
            self.ponte.iniciar()

    def test_background_js_regras_de_seguranca(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("node não instalado")
        script = r"""
const assert = require("assert");
const memSession = {};
const tabs = {
  10: { id: 10, url: "https://github.com/Samuel-Davi/jarvis" },
  11: { id: 11, url: "https://mail.google.com/mail" },
};
let criadas = 0;
const removidas = [];
global.chrome = {
  storage: {
    session: {
      async get(k) { return { [k]: memSession[k] }; },
      async set(obj) { Object.assign(memSession, obj); },
    },
  },
  tabs: {
    async create({ url }) { criadas += 1; return { id: 99, url }; },
    async get(id) {
      if (!tabs[id]) throw new Error("not found");
      return tabs[id];
    },
    async remove(id) { removidas.push(id); delete tabs[id]; },
    async query() { return []; },
  },
};
const bg = require("./extensao-musica/background.js");
(async () => {
  // 1) Sessão persiste em storage.session e muda se o Chrome reiniciar (storage zerar)
  const s1 = await bg.obterSessaoId();
  const s2 = await bg.obterSessaoId();
  assert.strictEqual(s1, s2);
  delete memSession.jarvis_sessao_id;
  const s3 = await bg.obterSessaoId();
  assert.notStrictEqual(s1, s3);

  // 2) Ordem expirada não cria aba
  const exp = await bg.executarOrdem({
    seq: 1, acao: "abrir_url", url: "https://github.com", expira_em: 1,
  }, 5000);
  assert.strictEqual(exp.ok, false);
  assert.strictEqual(exp.expirada, true);
  assert.strictEqual(criadas, 0);

  // 3) URLs não http(s) são recusadas
  assert.strictEqual(bg.urlHttpValida("javascript:alert(1)"), false);
  assert.strictEqual(bg.urlHttpValida("file:///etc/passwd"), false);
  assert.strictEqual(bg.urlHttpValida("https://github.com/u"), true);

  // 4) verificarAbas e fecharAbas conferem o host (não fecham aba reaproveitada!)
  const v = await bg.executarOrdem({
    seq: 2,
    acao: "verificar_abas",
    abas: [
      { id: 10, host: "github.com" },
      { id: 11, host: "github.com" },
      { id: 12, host: "github.com" },
    ],
  });
  assert.deepStrictEqual(v.ativas, [10]);

  const f = await bg.executarOrdem({
    seq: 3,
    acao: "fechar_abas",
    abas: [
      { id: 10, host: "github.com" },
      { id: 11, host: "github.com" },
    ],
  });
  assert.strictEqual(f.ok, true);
  assert.strictEqual(f.fechadas, 1);
  assert.deepStrictEqual(removidas, [10]);
  assert.ok(tabs[11], "aba reaproveitada para gmail não pode ser fechada");

  // 5) Subdomínios irmãos (pt.wikipedia -> en.wikipedia, lista.ml -> produto.ml) são compatíveis,
  //    host vazio NUNCA desliga a proteção, sufixos públicos/IPs/subdomínios Google/YT ficam isolados.
  assert.strictEqual(bg.hostCompativel("https://en.wikipedia.org/wiki/AI", "pt.wikipedia.org"), true);
  assert.strictEqual(bg.hostCompativel("https://produto.mercadolivre.com.br/x", "lista.mercadolivre.com.br"), true);
  assert.strictEqual(bg.hostCompativel("https://www.youtube.com/watch?v=1", "music.youtube.com"), false);
  assert.strictEqual(bg.hostCompativel("https://github.com/u", ""), false);
  // Donos diferentes em sufixos públicos e ccTLDs de 2 níveis NÃO podem casar:
  assert.strictEqual(bg.hostCompativel("https://user2.github.io/x", "user1.github.io"), false);
  assert.strictEqual(bg.hostCompativel("https://b.blogspot.com/", "a.blogspot.com"), false);
  assert.strictEqual(bg.hostCompativel("https://b.vercel.app/", "a.vercel.app"), false);
  assert.strictEqual(bg.hostCompativel("https://b.netlify.app/", "a.netlify.app"), false);
  assert.strictEqual(bg.hostCompativel("https://b.pages.dev/", "a.pages.dev"), false);
  assert.strictEqual(bg.hostCompativel("https://b.herokuapp.com/", "a.herokuapp.com"), false);
  assert.strictEqual(bg.hostCompativel("https://bar.co.za/", "foo.co.za"), false);
  assert.strictEqual(bg.hostCompativel("https://bar.com.cn/", "foo.com.cn"), false);
  assert.strictEqual(bg.hostCompativel("https://bar.gov.uk/", "foo.gov.uk"), false);
  assert.strictEqual(bg.hostCompativel("https://bar.ac.uk/", "foo.ac.uk"), false);
  assert.strictEqual(bg.hostCompativel("https://b.co.in/", "a.co.in"), false);
  assert.strictEqual(bg.hostCompativel("https://b.co.nz/", "a.co.nz"), false);
  // YouTube mobile (m.youtube.com) casa com youtube.com, mas continua separado do music.youtube.com:
  assert.strictEqual(bg.hostCompativel("https://m.youtube.com/watch?v=1", "youtube.com"), true);
  assert.strictEqual(bg.hostCompativel("https://m.youtube.com/watch?v=1", "music.youtube.com"), false);
  assert.strictEqual(bg.hostCompativel("https://music.youtube.com/watch?v=1", "youtube.com"), false);
  // IPs (IPv4 e IPv6) e suíte Google (mail != docs != busca) exigem correspondência exata:
  assert.strictEqual(bg.hostCompativel("http://192.168.0.1/", "10.9.0.1"), false);
  assert.strictEqual(bg.hostCompativel("http://10.9.0.1/b", "10.9.0.1"), true);
  assert.strictEqual(bg.hostCompativel("http://[::2]:8000/", "[::1]"), false);
  assert.strictEqual(bg.hostCompativel("https://docs.google.com/", "mail.google.com"), false);
  assert.strictEqual(bg.hostCompativel("https://mail.google.com/", "google.com"), false);
  assert.strictEqual(bg.hostCompativel("https://www.google.com/search?q=2", "google.com"), true);

  // 6) Se /ack devolver 409 (ordem expirou durante tabs.create), fecha a aba duplicada recém-criada!
  let abaCriadaId = 0;
  tabs[99] = { id: 99, url: "https://github.com/u" };
  global.fetch = async () => ({ status: 409 });
  await bg.processarOrdemConfirmada({
    seq: 4, acao: "abrir_url", url: "https://github.com/u", expira_em: Date.now() / 1000 + 60,
  });
  assert.ok(removidas.includes(99), "aba criada que recebeu 409 deve ser removida");

  // 7) Fallback em memória se chrome.storage.session lançar erro
  global.chrome.storage.session = {
    async get() { throw new Error("sem storage"); },
    async set() { throw new Error("sem storage"); },
  };
  const sFallback = await bg.obterSessaoId();
  assert.ok(typeof sFallback === "string" && sFallback.length >= 8);
})().catch((e) => { console.error(e); process.exit(1); });
"""
        r = subprocess.run([node, "-e", script], cwd=str(PASTA), capture_output=True, text=True, timeout=10)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)


if __name__ == "__main__":
    unittest.main()
