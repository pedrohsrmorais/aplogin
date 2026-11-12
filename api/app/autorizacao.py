"""
autorizacao.py
==============
Quem está chamando a API e o que pode fazer. Três jeitos de chamar:

  automação   header x-api-secret (aprap e outros robôs)        pode tudo, como antes
  app         Authorization: Bearer <token>  (app desktop)      conforme o papel no apusers
  web         cookie da interface web (+ X-Web nos POST)         conforme o papel; nunca recebe cookies
                                                                 das sessões (reservas e credenciais)

As rotas montam `Depends(exigir("<ação>"))`: rota nova sem isso fica sem autenticação, então toda
rota nova precisa declarar a ação (as ações estão em acesso.PERMISSOES).
"""

import hmac

from fastapi import Depends, Header, Request

from . import acesso, config, web


class Automacao:
    """Quem chama com o x-api-secret (máquinas, não pessoas)."""
    origem = "automacao"
    rotulo = "automação (x-api-secret)"

    def pode(self, _acao: str) -> bool:
        return True


AUTOMACAO = Automacao()


def conferir_secret(x_api_secret: str | None):
    if not x_api_secret:
        raise acesso.erro(401, "Header 'x-api-secret' ausente", "nao_autenticado")
    if not hmac.compare_digest(x_api_secret, config.API_SECRET):
        raise acesso.erro(401, "Secret inválido", "secret_invalido")


async def quem_chama(request: Request, x_api_secret: str | None = Header(default=None),
                     authorization: str | None = Header(default=None)):
    if x_api_secret:
        conferir_secret(x_api_secret)
        ator = AUTOMACAO
    elif authorization and authorization.lower().startswith("bearer "):
        ator = await acesso.usuario_do_token(authorization[7:].strip(), "app")
    else:
        ator = await web.usuario(request)
        if not ator:
            raise acesso.erro(401, "Entre com o seu usuário (ou a sessão expirou: entre de novo).", "nao_autenticado")
        if request.method not in ("GET", "HEAD") and request.headers.get("x-web") != "1":
            raise acesso.erro(403, "Pedido web sem o header X-Web", "csrf")
    request.state.ator = ator
    return ator


def exigir(acao: str, web_pode: bool = True):
    """Dependência da rota: exige a permissão `acao`. web_pode=False fecha a rota para a interface web
    (rotas que entregam os cookies das sessões)."""
    if acao not in acesso.PERMISSOES:
        raise ValueError(f"ação desconhecida: {acao}")

    async def dependencia(ator=Depends(quem_chama)):
        if ator is AUTOMACAO:
            return ator
        if ator.origem == "web" and not web_pode:
            raise acesso.erro(403, "Esta rota entrega os cookies das sessões: só pelo app desktop ou pelas automações.",
                              "so_app")
        if not ator.pode(acao):
            raise acesso.erro(403, f"Seu papel ({ator.papel}) não permite {acesso.DESCRICAO[acao]}. "
                                   f"Peça ao administrador do apusers.", "sem_permissao", papel=ator.papel)
        return ator

    return dependencia


def rotulo(request: Request, padrao: str = "app") -> str:
    ator = getattr(request.state, "ator", None)
    return getattr(ator, "rotulo", None) or padrao
