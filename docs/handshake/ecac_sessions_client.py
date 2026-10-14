"""
ecac_sessions_client.py
=======================
Cliente do protocolo de handshake da API de sessions do eCAC (POST /api/handshake).

Uso:
    from ecac_sessions_client import ClienteSessionsECAC, CertificadoLotado, HandshakeErro

    api = ClienteSessionsECAC("http://192.168.4.175:3067", os.environ["ECAC_API_SECRET"],
                              nome_cliente="robo-fiscal")
    dados = api.obter_cookie("varejo")             # profile_key, CNPJ ou id da session
    requests.get(url_ecac, headers={"Cookie": dados["cookie_header"]})

    # o cookie morreu no portal (ex.: DCTFWeb recusou a sessão):
    dados = api.renovar_cookie("varejo", "DCTFWEB_SEM_SESSAO", dados["logged_in_at"], "texto do erro")

    # 9.5 (lotado) em qualquer um dos dois: CertificadoLotado → pule o certificado

Dependência: requests
"""

import time
from datetime import datetime

import requests


class HandshakeErro(Exception):
    """A API respondeu com um código 9.x. A resposta completa fica em .resposta."""

    def __init__(self, resposta: dict):
        self.resposta = resposta
        self.codigo   = resposta.get("codigo")
        super().__init__(f"{self.codigo} {resposta.get('evento')}: {resposta.get('mensagem')}")


class CertificadoLotado(HandshakeErro):
    """9.5 — eCAC código 93003 (limite de dispositivos). PULE o certificado e siga o lote
    com os outros; .tentar_novamente_em_s diz quando ele volta a ser tentado."""

    @property
    def tentar_novamente_em_s(self) -> int | None:
        return (self.resposta.get("dados") or {}).get("tentar_novamente_em_s")


MOTIVOS_SESSAO = ("DCTFWEB_SEM_SESSAO", "ECAC_LOGIN", "SESSAO_CAIU", "CAIXA_POSTAL")


class ClienteSessionsECAC:
    def __init__(self, base_url: str, secret: str, nome_cliente: str = "robo",
                 timeout_http_s: int = 30, espera_max_s: int = 1020, log=print):
        """
        espera_max_s: quanto esperar o login manual (o servidor desiste em 15 min;
                      o padrão 17 min dá margem para receber o 9.6 dele).
        log:          função que recebe cada linha da troca de mensagens (None = silencioso).
        """
        self.url          = base_url.rstrip("/") + "/api/handshake"
        self.nome_cliente = nome_cliente
        self.timeout_http = timeout_http_s
        self.espera_max_s = espera_max_s
        self.log          = log or (lambda _msg: None)
        self.http         = requests.Session()
        self.http.headers.update({"x-api-secret": secret})

    def _enviar(self, corpo: dict) -> dict:
        r = self.http.post(self.url, json=corpo, timeout=self.timeout_http)
        try:
            resp = r.json()
        except ValueError:
            raise RuntimeError(f"Resposta fora do protocolo (HTTP {r.status_code}): {r.text[:200]}")
        if "codigo" not in resp:
            # ex.: 401 do x-api-secret — vem antes do protocolo
            raise RuntimeError(f"Resposta fora do protocolo (HTTP {r.status_code}): {resp}")
        self.log(f"[handshake] -> {corpo}")
        self.log(f"[handshake] <- {resp['codigo']} {resp['evento']} (ack={resp['ack']}) {resp['mensagem']}")
        return resp

    def obter_cookie(self, certificado: str | int) -> dict:
        """
        Conversa completa: 1 → 2 → (3 …) → 4. Retorna o 'dados' do 2.1:
            {certificado, logged_in_at, total_cookies, cookie_header, cookies}
        Levanta CertificadoLotado (9.5), HandshakeErro (outros 9.x) ou TimeoutError.
        """
        return self._conversa({"id": 2, "certificado": certificado}, certificado)

    def renovar_cookie(self, certificado: str | int, motivo: str, logged_in_at: str | None,
                       detalhe: str = "") -> dict:
        """
        O cookie recebido morreu no portal: 1 → 5 → (3 …) → 4. O servidor invalida o login
        informado ('Sair com Segurança' no eCAC) e faz um login novo. Retorna o 'dados' do
        2.1, com logged_in_at SEMPRE mais novo que o informado.
        motivo: DCTFWEB_SEM_SESSAO | ECAC_LOGIN | SESSAO_CAIU | CAIXA_POSTAL
        Levanta CertificadoLotado (9.5 → pular o certificado), HandshakeErro ou TimeoutError.
        """
        if motivo not in MOTIVOS_SESSAO:
            raise ValueError(f"motivo inválido: {motivo!r} (use um de {MOTIVOS_SESSAO})")
        corpo = {"id": 5, "certificado": certificado, "motivo": motivo,
                 "logged_in_at": logged_in_at, "detalhe": str(detalhe)[:500]}
        return self._conversa(corpo, certificado)

    def _conversa(self, pedido: dict, certificado) -> dict:
        abertura = self._enviar({"id": 1, "cliente": self.nome_cliente})
        if abertura["codigo"] != "1.1":
            raise HandshakeErro(abertura)
        conversa = abertura["conversa_id"]

        try:
            resp   = self._enviar({**pedido, "conversa_id": conversa})
            limite = time.monotonic() + self.espera_max_s

            if resp["codigo"] == "5.1":                 # login novo iniciado: acompanhar no passo 3
                resp = {**resp, "id": 3}

            while resp["id"] == 3:                      # 3.x = descoberta em andamento
                if time.monotonic() > limite:
                    raise TimeoutError(f"Login manual de '{certificado}' não concluiu em {self.espera_max_s}s")
                time.sleep((resp.get("proximo") or {}).get("aguardar_s") or 5)
                try:
                    resp = self._enviar({"id": 3, "conversa_id": conversa})
                except requests.RequestException as e:  # falha de rede passageira: tenta na próxima volta
                    self.log(f"[handshake] falha de rede no passo 3, tentando de novo: {e}")

            if resp["codigo"] == "2.1":
                return resp["dados"]
            if resp["codigo"] == "9.5":
                raise CertificadoLotado(resp)
            raise HandshakeErro(resp)
        finally:
            try:
                self._enviar({"id": 4, "conversa_id": conversa})
            except Exception:
                pass                                    # a conversa expira sozinha no servidor


def cookies_para_playwright(cookies: list[dict]) -> list[dict]:
    """Converte 'dados.cookies' para o formato de context.add_cookies() do Playwright."""
    convertidos = []
    for c in cookies:
        item = {
            "name":     c["nome"],
            "value":    c["valor"],
            "domain":   c["dominio"],
            "path":     c.get("path") or "/",
            "httpOnly": bool(c.get("http_only")),
            "secure":   bool(c.get("secure")),
        }
        if c.get("samesite") in ("Strict", "Lax", "None"):
            item["sameSite"] = c["samesite"]
        if c.get("expira"):
            item["expires"] = datetime.fromisoformat(c["expira"]).timestamp()
        convertidos.append(item)
    return convertidos
