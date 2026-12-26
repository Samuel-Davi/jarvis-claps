"""Testes da memória persistente com confirmação (memoria_fatos.py + fluxo na sessão)."""

import copy
import os
import stat
import sys
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest import mock

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from jarvis_claps import cli as claps  # noqa: E402
from jarvis_claps.llm import memoria_fatos  # noqa: E402
from test_sessao_fluxo import CFG, rodar_sessao  # noqa: E402


class TestRepositorioFatos(unittest.TestCase):
    def test_max_fatos_invalido(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                memoria_fatos.RepositorioFatos(Path(tmp) / "m.jsonl", max_fatos=0)

    def test_persiste_deduplica_permissao_e_busca(self):
        with tempfile.TemporaryDirectory() as tmp:
            arq = Path(tmp) / "memoria.jsonl"
            repo = memoria_fatos.RepositorioFatos(arq, max_fatos=3)
            f1 = repo.adicionar("Prefiro café sem açúcar")
            f1_dup = repo.adicionar("prefiro cafe sem acucar")
            self.assertEqual(f1.id, f1_dup.id)
            repo.adicionar("Uso Linux com PipeWire")
            self.assertEqual(stat.S_IMODE(arq.stat().st_mode), 0o600)

            # Recarrega do disco
            repo2 = memoria_fatos.RepositorioFatos(arq, max_fatos=3)
            self.assertEqual(len(repo2.listar()), 2)
            achados = repo2.buscar("cafe")
            self.assertEqual(achados[0].texto, "Prefiro café sem açúcar")

            # Limite max_fatos descarta os mais antigos
            repo2.adicionar("Fato 3")
            repo2.adicionar("Fato 4")
            self.assertEqual([f.texto for f in repo2.listar()],
                             ["Uso Linux com PipeWire", "Fato 3", "Fato 4"])

            # Remover por id e por consulta
            self.assertIsNotNone(repo2.remover("pipewire"))
            self.assertEqual(len(repo2.listar()), 2)
            self.assertIn("Fato 4", repo2.bloco_prompt())

    def test_tolera_linha_corrompida(self):
        with tempfile.TemporaryDirectory() as tmp:
            arq = Path(tmp) / "memoria.jsonl"
            arq.write_text('{"id":"a","texto":"Fato bom","criado_em":"2026-11-24"}\n{quebrado\n',
                           encoding="utf-8")
            repo = memoria_fatos.RepositorioFatos(arq)
            self.assertEqual([f.texto for f in repo.listar()], ["Fato bom"])


class TestIntencaoEConfirmacao(unittest.TestCase):
    def test_intencoes(self):
        self.assertEqual(
            memoria_fatos.intencao("Jarvis, lembra que eu prefiro café sem açúcar."),
            ("guardar", "eu prefiro café sem açúcar"),
        )
        self.assertEqual(
            memoria_fatos.intencao("Anota que meu fone é Bluetooth"),
            ("guardar", "meu fone é Bluetooth"),
        )
        self.assertEqual(
            memoria_fatos.intencao("Esquece que eu prefiro café"),
            ("esquecer", "eu prefiro cafe"),
        )
        self.assertEqual(
            memoria_fatos.intencao("Perfeito, agora esquece sobre o café"),
            ("esquecer", "o cafe"),
        )
        self.assertEqual(
            memoria_fatos.intencao("Apague o que você sabe sobre café"),
            ("esquecer", "cafe"),
        )
        self.assertEqual(
            memoria_fatos.intencao("Tá, apaga café da memória"),
            ("esquecer", "cafe"),
        )
        self.assertEqual(memoria_fatos.intencao("Beleza, então, você tem algo salvo na memória?"),
                         ("listar", ""))
        self.assertEqual(memoria_fatos.intencao("O que você tem na sua memória?"), ("listar", ""))
        self.assertEqual(memoria_fatos.intencao("O que está na sua memória?"), ("listar", ""))
        self.assertEqual(memoria_fatos.intencao("O que você lembra sobre mim?"), ("listar", ""))
        # Memória RAM / hardware não dispara listagem de fatos
        self.assertIsNone(memoria_fatos.intencao("O que tem na sua memória RAM?"))
        self.assertIsNone(memoria_fatos.intencao("O que está na memória do computador?"))
        # Negação e agenda não disparam memória
        self.assertIsNone(memoria_fatos.intencao("Não anota que eu gosto de chuva"))
        self.assertIsNone(memoria_fatos.intencao("Me lembre as aulas de amanhã"))

    def test_confirmacoes(self):
        for sim in ("Sim", "pode guardar", "Claro, Jarvis", "ok", "isso mesmo",
                    "Pode apagar a memória", "Sim, apague da memória", "Sim, pode salvar"):
            self.assertIs(memoria_fatos.resposta_confirmacao(sim), True, sim)
        for nao in ("Não", "cancela", "deixa pra lá", "não precisa", "Não, cancela isso"):
            self.assertIs(memoria_fatos.resposta_confirmacao(nao), False, nao)
        self.assertIsNone(memoria_fatos.resposta_confirmacao("Que horas são?"))
        self.assertIsNone(memoria_fatos.resposta_confirmacao("Sim, mas que horas são?"))

    def test_interrogacao_so_aceita_sim_pode_e_nao_exatos(self):  # revisão F1.3
        for frase, esperado in (("Sim?", True), ("Pode?", True), ("Não?", False),
                                ("Cancela?", False), ("Tá?", None), ("Ok?", None),
                                ("Beleza?", None), ("Isso?", None), ("Claro?", None),
                                ("Ah, sim?", None)):
            with self.subTest(frase=frase):
                self.assertIs(memoria_fatos.resposta_confirmacao(frase), esperado)

    def test_interrogacao_na_confirmacao_de_fechar(self):  # mesma função, verbos de fechar
        fechar = frozenset({"fechar", "fecha", "feche"})
        for frase, esperado in (("Sim?", True), ("Pode?", True), ("Não?", False),
                                ("Ok?", None), ("Tá?", None), ("Fecha?", None)):
            with self.subTest(frase=frase):
                self.assertIs(memoria_fatos.resposta_confirmacao(frase, verbos=fechar), esperado)

    def test_confirmacao_e_despachar(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = memoria_fatos.RepositorioFatos(Path(tmp) / "m.jsonl")
            conf = memoria_fatos.Confirmacao()

            cat, fala, mudou = memoria_fatos.despachar("guardar", "gosto de chá", repo, conf, True)
            self.assertEqual((cat, mudou), ("memoria pendente", False))
            self.assertIn("gosto de chá", fala)
            self.assertEqual(conf.pendente, ("guardar", "gosto de chá"))

            res = conf.resolver("sim", repo)
            self.assertEqual(res, ("memoria guardar confirmada", "Guardado na memória, senhor.", True))
            self.assertEqual([f.texto for f in repo.listar()], ["gosto de chá"])
            self.assertIsNone(conf.pendente)

            # "não" não grava
            memoria_fatos.despachar("guardar", "fato recusado", repo, conf, True)
            res_nao = conf.resolver("não", repo)
            self.assertEqual(res_nao, ("memoria guardar cancelada", "Tudo bem, não guardei, senhor.", False))
            self.assertEqual([f.texto for f in repo.listar()], ["gosto de chá"])

            # outro assunto devolve None e limpa a pendência
            memoria_fatos.despachar("guardar", "outro fato", repo, conf, True)
            self.assertIsNone(conf.resolver("que horas são?", repo))
            self.assertIsNone(conf.pendente)
            self.assertEqual([f.texto for f in repo.listar()], ["gosto de chá"])

            # esquecer sem achados
            cat_e, fala_e, mudou_e = memoria_fatos.despachar("esquecer", "astronomia", repo, conf, True)
            self.assertEqual((cat_e, mudou_e), ("memoria esquecer", False))
            self.assertIn("Não encontrei", fala_e)


class TestMemoriaNaSessao(unittest.TestCase):
    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)

    def _cfg_temp(self, tmp: str) -> dict:
        cfg = copy.deepcopy(CFG)
        cfg["memoria"] = {
            "ativo": True,
            "arquivo": str(Path(tmp) / "memoria.jsonl"),
            "max_fatos": 100,
            "max_no_prompt": 10,
            "confirmar": True,
        }
        return cfg

    def test_guardar_com_confirmacao_entra_no_prompt_e_persiste(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._cfg_temp(tmp)
            saida, _, ao_llm = rodar_sessao(
                cfg,
                [
                    "Jarvis, lembra que eu prefiro café sem açúcar",
                    "Sim, pode guardar",
                    "O que você lembra sobre mim?",
                    "tchau",
                ],
            )
            self.assertEqual(ao_llm, [])
            self.assertIn("turno: memoria pendente", saida)
            self.assertIn("(resposta privada; fora do log)", saida)
            self.assertIn("Guardado na memória, senhor.", saida)
            self.assertNotIn("eu prefiro café sem açúcar", saida)
            self.assertIn("turno: memoria guardar confirmada", saida)
            # Persiste no disco e entra no bloco do prompt
            repo = memoria_fatos.RepositorioFatos(Path(tmp) / "memoria.jsonl")
            self.assertEqual([f.texto for f in repo.listar()], ["eu prefiro café sem açúcar"])
            self.assertIn("eu prefiro café sem açúcar", repo.bloco_prompt())

    def test_cancelar_e_esquecer_e_mudar_de_assunto(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._cfg_temp(tmp)
            # 1) cancelar não grava
            saida1, _, _ = rodar_sessao(
                cfg,
                ["Lembra que eu gosto de chuva", "Não, cancela", "tchau"],
            )
            self.assertIn("Tudo bem, não guardei, senhor.", saida1)
            self.assertEqual(memoria_fatos.RepositorioFatos(Path(tmp) / "memoria.jsonl").listar(), [])

            # 2) mudar de assunto descarta confirmação e responde o novo pedido
            saida2, _, _ = rodar_sessao(
                cfg,
                ["Lembra que eu moro em Manaus", "Que horas são?", "tchau"],
            )
            self.assertIn("turno: hora", saida2)
            self.assertEqual(memoria_fatos.RepositorioFatos(Path(tmp) / "memoria.jsonl").listar(), [])

            # 3) adicionar e depois esquecer com confirmação
            repo = memoria_fatos.RepositorioFatos(Path(tmp) / "memoria.jsonl")
            repo.adicionar("Meu editor favorito é VS Code")
            saida3, _, _ = rodar_sessao(
                cfg,
                ["Esquece sobre editor favorito", "Sim", "tchau"],
            )
            self.assertIn("turno: memoria pendente", saida3)
            self.assertNotIn("Meu editor favorito é VS Code", saida3)
            self.assertIn("Apagado da memória, senhor.", saida3)
            self.assertEqual(memoria_fatos.RepositorioFatos(Path(tmp) / "memoria.jsonl").listar(), [])

    def test_parar_cancela_pendencia_de_memoria(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._cfg_temp(tmp)
            cfg["pesquisa"]["cmd"] = ["true"]
            saida, _, _ = rodar_sessao(
                cfg,
                ["anota que eu gosto de chá verde", "para", "sim", "tchau"],
            )
            self.assertEqual(memoria_fatos.RepositorioFatos(Path(tmp) / "memoria.jsonl").listar(), [])
            self.assertIn("turno: memoria pendente descartada", saida)

    def test_log_nao_vaza_conteudo_dos_fatos(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._cfg_temp(tmp)
            cfg["pesquisa"]["cmd"] = ["true"]
            saida, _, _ = rodar_sessao(
                cfg,
                [
                    "anota que minha cor favorita é azul-petróleo",
                    "repete",
                    "sim",
                    "o que você lembra sobre mim",
                    "tchau",
                ],
                verboso=True,
            )
            self.assertNotIn("azul-petróleo", saida)
            self.assertIn("turno: memoria guardar confirmada", saida)
            repo = memoria_fatos.RepositorioFatos(Path(tmp) / "memoria.jsonl")
            self.assertEqual(len(repo.listar()), 1)


class TestRespostaReusaFato(unittest.TestCase):
    def _repo(self, tmp):
        repo = memoria_fatos.RepositorioFatos(Path(tmp) / "memoria.jsonl")
        repo.adicionar("eu moro em Manaus")
        repo.adicionar("minha cor favorita é verde")
        repo.adicionar("tenho dois gatos")
        return repo

    def test_detecta_reuso_so_quando_o_fato_aparece(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(tmp)
            self.assertTrue(repo.reutiliza("O senhor mora em Manaus, certo?"))
            self.assertTrue(repo.reutiliza("Sua cor favorita é o verde."))
            # resposta curta só com o dado sensível também é mascarada
            self.assertTrue(repo.reutiliza("Em Manaus, senhor."))
            self.assertTrue(repo.reutiliza("O senhor tem gato."))  # singular/plural
            self.assertTrue(repo.reutiliza("Gosta dos verdes."))
            self.assertEqual(repo.fato_reutilizado("Em Manaus, senhor.").categoria, "geral")
            self.assertFalse(repo.reutiliza("Está calor hoje, senhor."))
            self.assertFalse(repo.reutiliza(""))

    def test_log_nao_mostra_resposta_que_reusa_fato(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = copy.deepcopy(CFG)
            cfg["memoria"] = {"ativo": True, "arquivo": str(Path(tmp) / "memoria.jsonl"),
                              "max_fatos": 100, "max_no_prompt": 10, "confirmar": True}
            self._repo(tmp)
            resposta = "O senhor mora em Manaus, certo?"
            saida, _, ao_llm = rodar_sessao(
                cfg, ["Jarvis, em que cidade fica o meu escritório", "tchau"],
                resposta_llm=lambda _f: resposta)
            self.assertEqual(len(ao_llm), 1)
            self.assertNotIn("Manaus", saida)
            self.assertIn(f"resposta com fato da memória, categoria geral; {len(resposta)} caracteres", saida)

    def test_resposta_sem_fato_continua_no_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = copy.deepcopy(CFG)
            cfg["memoria"] = {"ativo": True, "arquivo": str(Path(tmp) / "memoria.jsonl"),
                              "max_fatos": 100, "max_no_prompt": 10, "confirmar": True}
            self._repo(tmp)
            saida, _, _ = rodar_sessao(
                cfg, ["Jarvis, me explica o que é DNS", "tchau"],
                resposta_llm=lambda _f: "DNS traduz nomes em endereços.")
            self.assertIn("DNS traduz nomes em endereços.", saida)


if __name__ == "__main__":
    unittest.main()
