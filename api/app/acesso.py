"""
acesso.py
=========
Login central (apusers): quem é o usuário, o que ele pode fazer e a atividade dele.

O app desktop e a web NUNCA falam com o apusers direto. A chave do serviço (APUSERS_KEY) fica só
aqui no servidor; o app recebe só o token pessoal do usuário (POST /api/auth/login).

  - Token: conferido no apusers (POST /v1/auth/verify, cache de 30 s no cliente). Tirar o acesso,
    desativar a pessoa ou trocar o papel vale em até 30 s, sem depender do app.
  - Permissões: por papel. O aplogin declara os papéis no apusers ao subir (PAPEIS); o administrador
    escolhe o papel de cada pessoa no painel do apusers. Sem papel = PAPEL_PADRAO (só ver).
  - Atividade:
      ações (verificar, logar, usar...)  registradas AQUI, na rota que executa (app e web iguais,
                                          e ninguém "esquece" de mandar);
      tempo de tela e presença           o app/web manda em POST /api/atividade, no formato do apusers,
                                          e a API repassa sem traduzir (o app decide o nome da tela).
  - apusers fora do ar: login e conferência de token respondem 503; as automações (x-api-secret)
    seguem funcionando, porque não dependem do apusers.
"""

import asyncio
import logging
import urllib.error
from dataclasses import dataclass

from fastapi import HTTPException

from . import config
from .apusers_client import ApUsers, ApUsersErro

logger = logging.getLogger("acesso")

# Papéis que o aplogin declara no apusers (PATCH /v1/service/me ao subir). A lista é do código:
# o que o admin editar no painel volta a ser esta no próximo arranque.
PAPEIS = [
    {"role": "visualizador", "description": "Vê sessões, reservas e logs"},
    {"role": "operador", "description": "Também loga, verifica, usa e libera sessões"},
    {"role": "gestor", "description": "Também apaga logins e vê as credenciais das sessões (no app)"},
]
NOMES_PAPEIS = {p["role"] for p in PAPEIS}

# Ação → papéis que podem. As automações (x-api-secret) podem tudo.
PERMISSOES = {
    "ver":         {"visualizador", "operador", "gestor"},
    "verificar":   {"operador", "gestor"},
    "logar":       {"operador", "gestor"},
    "usar":        {"operador", "gestor"},
    "liberar":     {"operador", "gestor"},
    "apagar":      {"gestor"},
    "credenciais": {"gestor"},
}
DESCRICAO = {
    "ver": "ver as sessões", "verificar": "verificar sessões", "logar": "logar sessões",
    "usar": "usar sessões", "liberar": "liberar sessões", "apagar": "apagar logins",
    "credenciais": "ver as credenciais das sessões",
}

# Motivos do apusers (POST /v1/auth/verify) → mensagem para a pessoa.
MENSAGENS = {
    "token_expirado": "Sua sessão expirou: renove ou entre de novo.",
    "token_invalido": "Sessão inválida: entre de novo.",
    "sessao_invalida": "Sessão inválida: entre de novo.",
    "sessao_encerrada": "Sua sessão foi encerrada: entre de novo.",
    "acesso_restrito": "Você não tem mais acesso a este serviço. Peça ao administrador do apusers.",
    "usuario_inativo": "Seu usuário foi desativado. Procure o administrador.",
    "usuario_pendente": "Seu cadastro ainda está aguardando a aprovação do administrador.",
    "servico_desativado": "Este serviço foi desativado no apusers.",
}
MOTIVOS_403 = {"acesso_restrito", "usuario_inativo", "usuario_pendente", "servico_desativado"}


def erro(status: int, mensagem: str, codigo: str, **extra) -> HTTPException:
    """Erro com código estável (o app e a web decidem pelo `codigo`, a `mensagem` é para a pessoa)."""
    return HTTPException(status, {"mensagem": mensagem, "codigo": codigo, **extra})


# ── Cliente do apusers ───────────────────────────────────────────────────────

_cliente: ApUsers | None = None


def configurado() -> bool:
    return bool(config.APUSERS_URL and config.APUSERS_KEY)


def cliente() -> ApUsers:
    global _cliente
    if not configurado():
        raise erro(503, "Login central não configurado: defina APUSERS_URL e APUSERS_KEY no .env da API.",
                   "login_central_desligado")
    if _cliente is None:
        _cliente = ApUsers(config.APUSERS_URL, config.APUSERS_KEY, timeout=8.0, intervalo_envio=5.0,
                           cache_verificacao_s=30.0)
    return _cliente


async def chamar(fn, *args, **kw):
    """Chama o apusers fora do event loop (o cliente é síncrono) e traduz as falhas:
    rede fora → 503; chave do serviço errada → 503; erro do usuário → mesmo status e código do apusers."""
    try:
        return await asyncio.to_thread(fn, *args, **kw)
    except ApUsersErro as e:
        if e.code in ("chave_invalida", "chave_ausente"):
            logger.error(f"[login central] o apusers recusou a APUSERS_KEY ({e.code})")
            raise erro(503, "A chave do aplogin no apusers (APUSERS_KEY) foi recusada. Avise o responsável pela API.",
                       "login_central_mal_configurado")
        extra = {k: v for k, v in (e.corpo or {}).items() if k in ("pedido", "retry_after_s", "detalhes")}
        raise erro(e.status, e.message, e.code, **extra)
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
        logger.warning(f"[login central] apusers fora do ar ({config.APUSERS_URL}): {e}")
        raise erro(503, "Login central (apusers) fora do ar. Tente de novo em instantes.", "login_central_fora")


# ── Usuário ──────────────────────────────────────────────────────────────────

@dataclass
class Usuario:
    id: str
    email: str
    nome: str
    papel: str
    origem: str                 # "app" (desktop) | "web"
    sessao: str | None = None   # sessão no apusers

    def pode(self, acao: str) -> bool:
        return self.papel in PERMISSOES.get(acao, ())

    @property
    def permissoes(self) -> list[str]:
        return sorted(a for a, papeis in PERMISSOES.items() if self.papel in papeis)

    @property
    def rotulo(self) -> str:
        return f"{self.nome} <{self.email}>"

    def publico(self) -> dict:
        return {"id": self.id, "email": self.email, "nome": self.nome, "papel": self.papel,
                "permissoes": self.permissoes, "origem": self.origem}


def _papel(role: str | None) -> str:
    return role if role in NOMES_PAPEIS else config.PAPEL_PADRAO


def _usuario(user: dict, access: dict | None, origem: str, sessao: str | None = None) -> Usuario:
    return Usuario(id=user["id"], email=user["email"], nome=user.get("name") or user["email"],
                   papel=_papel((access or {}).get("role")), origem=origem, sessao=sessao)


async def usuario_do_token(token: str, origem: str) -> Usuario:
    """Confere o token no apusers (com cache curto). Inválido → 401 (ou 403 se o acesso foi tirado)."""
    v = await chamar(cliente().verificar, token)
    if not v.get("active"):
        motivo = v.get("reason") or "sessao_invalida"
        raise erro(403 if motivo in MOTIVOS_403 else 401, MENSAGENS.get(motivo, "Sessão inválida: entre de novo."), motivo)
    return _usuario(v["user"], v.get("access"), origem, v.get("session_id"))


def _tokens(r: dict) -> dict:
    return {k: r.get(k) for k in ("access_token", "refresh_token", "expires_in", "refresh_expires_in")}


async def login(email: str, senha: str, ip: str | None, origem: str) -> tuple[dict, Usuario]:
    """Login NESTE serviço. Sem acesso: 403 acesso_restrito (o apusers já abre o pedido para o admin)."""
    r = await chamar(cliente().login, email, senha, True, ip)
    usuario = _usuario(r["user"], r.get("access"), origem, r.get("session_id"))
    logger.info(f"[login central] {usuario.rotulo} entrou pelo {origem} (papel {usuario.papel})")
    return _tokens(r), usuario


async def renovar(refresh_token: str) -> dict:
    return _tokens(await chamar(cliente().refresh, refresh_token))


async def sair(access_token: str | None = None, usuario: Usuario | None = None):
    """Encerra a sessão no apusers e marca a presença como 'saiu'. Falha aqui não impede a saída."""
    if usuario:
        presenca(usuario, status="saiu")
    if access_token and configurado():
        try:
            await chamar(cliente().logout, access_token)
        except HTTPException:
            pass


async def cadastrar(email: str, nome: str, senha: str, ip: str | None, **extra) -> dict:
    """Autocadastro pelo aplogin: a conta fica pendente e, aprovada, já vem com acesso a este serviço."""
    dados = {k: v for k, v in extra.items() if v}
    return await chamar(cliente().cadastrar, email, nome, senha, ip=ip, **dados)


# ── Atividade ────────────────────────────────────────────────────────────────

def registrar_acao(ator, nome: str, detalhe: str | None = None, **dados):
    """Ação feita por uma pessoa (app ou web), registrada pela rota que executou. Vai em lote, em segundo
    plano: o apusers fora do ar nunca atrasa nem derruba a rota. Automações não entram aqui."""
    if not isinstance(ator, Usuario) or not configurado():
        return
    try:
        cliente().acao(ator.id, nome, detalhe, {"origem": ator.origem, **dados})
    except Exception:
        logger.debug("[login central] falha ao enfileirar ação", exc_info=True)


def repassar_eventos(usuario: Usuario, eventos: list[dict]):
    """Eventos medidos pelo app/web (tempo de tela, ações de tela), já no formato do apusers."""
    for ev in eventos:
        meta = {**(ev.get("metadata") or {}), "origem": usuario.origem}
        cliente().enfileirar({**ev, "user_id": usuario.id, "metadata": meta})


def presenca(usuario: Usuario, screen: str | None = None, activity: str | None = None, status: str = "ativo"):
    """'O que a pessoa está fazendo agora'. Dispara e não espera (o cliente engole as falhas)."""
    if not configurado():
        return
    try:
        c = cliente()
        asyncio.get_running_loop().run_in_executor(None, lambda: c.presenca(usuario.id, screen, activity, status))
    except Exception:
        logger.debug("[login central] falha ao mandar presença", exc_info=True)


# ── Ciclo de vida ────────────────────────────────────────────────────────────

async def declarar_papeis():
    """Ao subir: confere a chave e declara os papéis do aplogin no apusers. Não impede o arranque."""
    if not configurado():
        logger.warning("[login central] APUSERS_URL/APUSERS_KEY ausentes: ninguém entra pela web nem pelo app "
                       "(as automações com x-api-secret seguem funcionando)")
        return
    try:
        r = await chamar(cliente().atualizar_servico, roles=PAPEIS)
        logger.info(f"[login central] conectado ao apusers em {config.APUSERS_URL} como "
                    f"'{(r.get('service') or {}).get('slug')}'; papéis: {', '.join(sorted(NOMES_PAPEIS))}")
    except HTTPException as e:
        logger.warning(f"[login central] não deu para declarar os papéis agora: {e.detail}")


async def encerrar():
    """Ao desligar: manda o que ainda está na fila de atividade."""
    if _cliente is not None:
        await asyncio.to_thread(_cliente.fechar)
