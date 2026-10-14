/**
 * handshake.controller.js
 * =======================
 * Protocolo de conversa passo a passo entre o cliente e o servidor de sessions.
 *
 *   Cliente envia  { id: <passo>, conversa_id, ... }
 *   Servidor responde { ref: <id recebido>, ack: 1|0, id: <passo do servidor>,
 *                       codigo: "<passo>.<sub>", evento, mensagem, proximo, dados }
 *
 *   1 ABERTURA          → 1.1 pedido recebido (conversa aberta)
 *   2 PEDIDO_COOKIE     → 2.1 cookie entregue | 3.x descoberta da sessão iniciada
 *   3 DESCOBERTA_SESSAO → 3.x andamento do login manual | 2.1 cookie entregue
 *   4 ENCERRAMENTO      → 4.1 conversa encerrada (cliente confirma o recebimento)
 *   5 SESSAO_EXPIRADA   → 5.1 login informado invalidado, login novo iniciado (segue no passo 3)
 *                         | 2.1 já existe login mais novo | 9.5 lotado (pular o certificado)
 *   9 ERRO              → 9.x (ack 0 = request recusada; ack 1 = aceita, mas falhou)
 *
 * Regra do passo 5: nesta conversa, o 2.1 nunca traz um logged_in_at igual ou mais
 * velho que o informado pelo cliente.
 *
 * Catálogo completo: GET /api/handshake/protocolo
 */

const { randomUUID } = require("crypto");
const loginManual    = require("../services/login_manual.service");
const sessions       = require("../services/sessions.service");
const keepalive      = require("../services/keepalive.service");

const CONVERSA_TTL_S = parseInt(process.env.HANDSHAKE_TTL_S || "1800", 10);
const POLL_S         = parseInt(process.env.HANDSHAKE_POLL_S || "5", 10);

const PASSOS = {
  1: { nome: "ABERTURA",          envia: { id: 1, cliente: "(opcional) quem está pedindo" } },
  2: { nome: "PEDIDO_COOKIE",     envia: { id: 2, conversa_id: "c-…", certificado: "id da session, profile_key, CNPJ, empresa ou nome" } },
  3: { nome: "DESCOBERTA_SESSAO", envia: { id: 3, conversa_id: "c-…" } },
  4: { nome: "ENCERRAMENTO",      envia: { id: 4, conversa_id: "c-…" } },
  5: { nome: "SESSAO_EXPIRADA",   envia: {
    id: 5, conversa_id: "c-…", certificado: "id da session, profile_key ou CNPJ",
    motivo: "DCTFWEB_SEM_SESSAO | ECAC_LOGIN | SESSAO_CAIU | CAIXA_POSTAL",
    logged_in_at: "logged_in_at do cookie que morreu (veio no 2.1)", detalhe: "(opcional) texto livre",
  } },
  9: { nome: "ERRO",              envia: null },
};

const MOTIVOS_SESSAO = {
  DCTFWEB_SEM_SESSAO: "o DCTFWeb recusou a sessão",
  ECAC_LOGIN:         "o cookie não autenticou no eCAC",
  SESSAO_CAIU:        "a sessão caiu no meio do lote",
  CAIXA_POSTAL:       "o aviso da Caixa Postal ficou preso na sessão",
};

const CODIGOS = {
  "1.1": { ack: 1, http: 200, evento: "PEDIDO_RECEBIDO",
           mensagem: "Pedido recebido — conversa aberta. Envie o passo 2 com o certificado." },
  "2.1": { ack: 1, http: 200, evento: "COOKIE_ENTREGUE",
           mensagem: "Cookie do certificado entregue. Confirme o recebimento com o passo 4." },
  "3.1": { ack: 1, http: 202, evento: "DESCOBERTA_INICIADA",
           mensagem: "Sem session ativa — iniciando a descoberta da sessão." },
  "3.2": { ack: 1, http: 202, evento: "NA_FILA",
           mensagem: "Na fila — outro certificado está em login manual." },
  "3.3": { ack: 1, http: 202, evento: "ABRINDO_CHROME",
           mensagem: "Abrindo o Chrome na página de login do eCAC." },
  "3.4": { ack: 1, http: 202, evento: "AGUARDANDO_OPERADOR",
           mensagem: "Chrome aberto — aguardando o operador resolver o captcha e escolher o certificado." },
  "3.5": { ack: 1, http: 202, evento: "CAPTURANDO_COOKIES",
           mensagem: "Portal eCAC alcançado — conferindo o certificado e capturando os cookies." },
  "3.6": { ack: 1, http: 202, evento: "LOGIN_AUTOMATICO",
           mensagem: "Fora do horário com operador — login automático (standalone) em andamento." },
  "4.1": { ack: 1, http: 200, evento: "CONVERSA_ENCERRADA",
           mensagem: "Conversa encerrada." },
  "5.1": { ack: 1, http: 202, evento: "SESSAO_EXPIRADA_REGISTRADA",
           mensagem: "Sessão informada invalidada — login novo iniciado. Siga com o passo 3 até o 2.1." },
  "9.1": { ack: 0, http: 400, evento: "REQUISICAO_INVALIDA",
           mensagem: "Requisição fora do protocolo." },
  "9.2": { ack: 0, http: 404, evento: "CONVERSA_INVALIDA",
           mensagem: "conversa_id desconhecido, expirado ou já encerrado — abra outra com o passo 1." },
  "9.3": { ack: 0, http: 409, evento: "PASSO_FORA_DE_ORDEM",
           mensagem: "Passo fora de ordem para esta conversa." },
  "9.4": { ack: 0, http: 404, evento: "CERTIFICADO_NAO_ENCONTRADO",
           mensagem: "Certificado não encontrado." },
  "9.5": { ack: 1, http: 503, evento: "CERTIFICADO_LOTADO",
           mensagem: "Certificado lotado no eCAC (código 93003) — PULE este certificado e siga para o próximo até a liberação." },
  "9.6": { ack: 1, http: 503, evento: "LOGIN_FALHOU",
           mensagem: "Login não concluído." },
};

const REGRAS = [
  "Toda request leva 'id' (passo). Toda resposta devolve 'ref' = esse id e 'ack' (1 confirmado, 0 recusado).",
  "'id' + 'codigo' da resposta dizem em que passo o servidor está; 'evento' é o nome legível do código.",
  "O passo 1 abre a conversa e devolve 'conversa_id' — obrigatório em todos os passos seguintes.",
  "Passo 2 pede o cookie: 2.1 = entregue na hora; 3.x = sem session, o servidor iniciou a descoberta.",
  "Durante 3.x o cliente repete o passo 3 a cada 'proximo.aguardar_s' segundos até receber 2.1 ou 9.x.",
  `Modo da descoberta: ${loginManual.descricaoHorario()}. Automático = 3.6; manual = 3.3/3.4.`,
  "Depois do 2.1 o cliente envia o passo 4 confirmando o recebimento (encerra a conversa).",
  "'proximo' sempre diz qual id o cliente deve enviar a seguir (null = conversa terminada).",
  "9.1–9.4 (ack 0): a request foi recusada, nada mudou no servidor. 9.5–9.6 (ack 1): aceita, mas a descoberta falhou; para tentar de novo, reenvie o passo 2.",
  "9.5 = certificado lotado no eCAC (dados.pular_certificado = true): pule este certificado e siga com os outros (passo 2 com OUTRO certificado). Ele só volta a ser tentado após 'dados.tentar_novamente_em_s'.",
  "Passo 5: quando um cookie morrer no portal, envie { id: 5, certificado, motivo, logged_in_at }. 5.1 = login novo iniciado (siga no passo 3); 2.1 = já havia login mais novo; 9.5 = lotado (pule o certificado); 9.6 = login falhou.",
  "Depois de um passo 5, o 2.1 desta conversa nunca traz um logged_in_at igual ou mais velho que o informado.",
  `A conversa expira após ${CONVERSA_TTL_S}s sem mensagens. Encerrar (4) não cancela um login manual em andamento.`,
];

// conversa_id → conversa
const _conversas = new Map();

function _limparExpiradas() {
  const limite = Date.now() - CONVERSA_TTL_S * 1000;
  for (const [id, c] of _conversas) if (c.atualizada < limite) _conversas.delete(id);
}

function _esperado(conversa) {
  if (!conversa) return 1;
  if (!conversa.certId) return 2;
  if (conversa.entregue) return 4;
  return conversa.job ? 3 : 2;
}

function _proximoPadrao(codigo, conversa) {
  const passo = codigo.split(".")[0];
  if (codigo === "1.1") return { id: 2 };
  if (codigo === "2.1") return { id: 4 };
  if (passo === "3" || codigo === "5.1") return { id: 3, aguardar_s: POLL_S };
  if (codigo === "4.1") return null;
  if (codigo === "9.2") return { id: 1 };
  if (codigo === "9.4" || codigo === "9.6") return { id: 2 };
  return { id: _esperado(conversa) };
}

function _certificado(conversa) {
  return conversa?.certId ? conversa.ident : null;
}

/** Session entregável NESTA conversa: ativa e, se o cliente já informou um login morto
 *  (passo 5) deste certificado, com logged_in_at estritamente mais novo que ele. */
function _disponivel(conversa, data) {
  if (!sessions.sessionDisponivel(data)) return false;
  const morto = conversa?.loginMorto;
  if (!morto || morto.certId !== data.id) return true;
  const atual = Date.parse(data.logged_in_at);
  return Number.isFinite(atual) && atual > morto.ms;
}

/** Loga a troca: sempre no console; na janela do login manual quando há um job ligado
 *  (no passo 3, só quando o código muda — senão cada consulta enche a janela). */
function _registrar(req, conversa, corpo) {
  const cid    = corpo.conversa_id || "-";
  const quem   = conversa?.cliente || req.ip;
  const cert   = req.body?.certificado != null ? ` certificado='${req.body.certificado}'` : "";
  const linhas = [
    `→ HANDSHAKE id=${corpo.ref}${cert} | conversa ${cid} | cliente ${quem}`,
    `← HANDSHAKE ${corpo.codigo} ${corpo.evento} (ack=${corpo.ack}) | conversa ${cid} | ${corpo.mensagem}`,
  ];

  const job = conversa?.job;
  if (job && (corpo.ref !== 3 || corpo.codigo !== conversa.ultimoCodigo)) {
    for (const l of linhas) loginManual.logJob(job, l);
  } else {
    for (const l of linhas) console.log(`[Handshake] ${l}`);
  }
  if (conversa) conversa.ultimoCodigo = corpo.codigo;
}

function _responder(req, res, conversa, ref, codigo, { mensagem, proximo, dados } = {}) {
  const def   = CODIGOS[codigo];
  const corpo = {
    ref,
    ack:         def.ack,
    id:          Number(codigo.split(".")[0]),
    codigo,
    evento:      def.evento,
    mensagem:    mensagem || def.mensagem,
    conversa_id: conversa?.id || req.body?.conversa_id || null,
    proximo:     proximo === undefined ? _proximoPadrao(codigo, conversa) : proximo,
    ...(dados ? { dados } : {}),
    ts:          new Date().toISOString(),
  };
  if (conversa) conversa.atualizada = Date.now();
  _registrar(req, conversa, corpo);
  return res.status(def.http).json(corpo);
}

function _entregar(req, res, conversa, ref, sessao) {
  const d = sessao.data;
  sessions.marcarUso(sessao.caminho, d);
  conversa.entregue = true;
  return _responder(req, res, conversa, ref, "2.1", {
    mensagem: `Cookie do certificado '${d.nome}' entregue. Confirme o recebimento com o passo 4.`,
    dados: {
      certificado:   _certificado(conversa),
      logged_in_at:  d.logged_in_at,
      total_cookies: d.cookies.length,
      cookie_header: sessions.cookieHeader(d.cookies),
      cookies:       d.cookies,
    },
  });
}

/** Certificado lotado no eCAC: o cliente deve pedir OUTRO certificado até a liberação. */
function _responderIndisponivel(req, res, conversa, ref, ind) {
  const restante = ind?.restante_s || null;
  if (restante) res.set("Retry-After", String(restante));
  return _responder(req, res, conversa, ref, "9.5", {
    mensagem: `Certificado '${conversa.nome}' LOTADO no eCAC (código 93003: limite de dispositivos conectados). ` +
              `Pule este certificado e siga para o próximo` +
              (restante ? `; ele volta a ser tentado em ${Math.ceil(restante / 60)} min.` : "."),
    proximo:  { id: 2, aguardar_s: null },
    dados:    {
      certificado:           _certificado(conversa),
      codigo_ecac:           "93003",
      pular_certificado:     true,
      use_outro_certificado: true,
      indisponivel_desde:    ind?.desde || null,
      origem:                ind?.origem || null,
      tentar_novamente_em_s: restante,
    },
  });
}

function _indisponibilidadeAtual(conversa) {
  const sessao = sessions.procurarSession(conversa.certId);
  return sessao ? sessions.indisponibilidade(sessao.data) : null;
}

/** Traduz o estado do job de login manual em 3.x / 2.1 / 9.5 / 9.6. */
function _estadoDescoberta(req, res, conversa, ref) {
  const job  = conversa.job;
  const base = { certificado: _certificado(conversa), job_id: job.id, modo: job.modo || null };

  switch (job.status) {
    case "fila":
      return _responder(req, res, conversa, ref, "3.2", {
        dados: { ...base, posicao_fila: loginManual.posicaoNaFila(job) },
      });
    case "rodando": {
      const codigo = {
        abrindo_chrome:     "3.3",
        aguardando_humano:  "3.4",
        capturando_cookies: "3.5",
        login_automatico:   "3.6",
      }[job.etapa] || "3.1";
      return _responder(req, res, conversa, ref, codigo, {
        dados: { ...base, etapa: job.etapa || null, url: job.url || null },
      });
    }
    case "lotado":
      return _responderIndisponivel(req, res, conversa, ref, _indisponibilidadeAtual(conversa));
    case "ok": {
      const sessao = sessions.procurarSession(conversa.certId);
      if (sessao && _disponivel(conversa, sessao.data)) return _entregar(req, res, conversa, ref, sessao);
      return _responder(req, res, conversa, ref, "9.6", {
        mensagem: "Login concluído, mas não há session ativa mais nova que o login informado.", dados: base,
      });
    }
    default:
      return _responder(req, res, conversa, ref, "9.6", {
        mensagem: `Login ${job.modo || ""} não concluído: ${job.motivo || "motivo desconhecido"}`.replace("  ", " "),
        dados: base,
      });
  }
}

// ── Passos ────────────────────────────────────────────────────────────────────

function _abrir(req, res, body) {
  const conversa = {
    id:           `c-${randomUUID().split("-")[0]}`,
    cliente:      String(body.cliente || req.ip).slice(0, 60),
    atualizada:   Date.now(),
    certId:       null,
    nome:         null,
    job:          null,
    entregue:     false,
    ultimoCodigo: null,
  };
  _conversas.set(conversa.id, conversa);
  return _responder(req, res, conversa, 1, "1.1", { dados: { expira_sem_mensagens_s: CONVERSA_TTL_S } });
}

function _pedirCookie(req, res, conversa, body) {
  const pedido = String(body.certificado ?? "").trim();
  if (!pedido) {
    return _responder(req, res, conversa, 2, "9.1", {
      mensagem: "Campo 'certificado' obrigatório no passo 2 (id da session, profile_key, CNPJ, empresa ou nome).",
    });
  }

  const sessao = sessions.procurarSession(pedido);
  if (!sessao) {
    return _responder(req, res, conversa, 2, "9.4", { mensagem: `Certificado '${pedido}' não encontrado.` });
  }

  Object.assign(conversa, {
    certId:   sessao.data.id,
    nome:     sessao.data.nome,
    ident:    sessions.identificacao(sessao.data),
    job:      null,
    entregue: false,
  });

  if (_disponivel(conversa, sessao.data)) return _entregar(req, res, conversa, 2, sessao);

  const bloq = sessions.bloqueio(sessao.data);
  if (bloq) return _responderIndisponivel(req, res, conversa, 2, bloq);

  conversa.job = loginManual.obterOuCriarJob(conversa.certId, conversa.nome).job;
  return _estadoDescoberta(req, res, conversa, 2);
}

function _acompanhar(req, res, conversa) {
  if (!conversa.certId) {
    return _responder(req, res, conversa, 3, "9.3", {
      mensagem: "Passo 3 só depois do passo 2 — nenhum certificado foi pedido nesta conversa.",
    });
  }

  // A session pode ter ficado ativa por outro caminho (painel, outro cliente)
  const sessao = sessions.procurarSession(conversa.certId);
  if (sessao && _disponivel(conversa, sessao.data)) return _entregar(req, res, conversa, 3, sessao);

  if (!conversa.job) {
    return _responder(req, res, conversa, 3, "9.3", {
      mensagem: "Não há descoberta em andamento nesta conversa — envie o passo 2.",
    });
  }
  return _estadoDescoberta(req, res, conversa, 3);
}

/**
 * Passo 5: o cliente avisa que o cookie de um login morreu no portal.
 *   - session já tem login mais novo que o informado → 2.1 na hora
 *   - senão: encerra a sessão velha no eCAC (libera a vaga), marca a session inativa,
 *     e inicia o login novo → 5.1 (o cliente segue no passo 3)
 *   - certificado lotado → 9.5 (pular o certificado)
 */
async function _sessaoExpirada(req, res, conversa, body) {
  const motivo = String(body.motivo ?? "").trim().toUpperCase();
  if (!motivo) {
    return _responder(req, res, conversa, 5, "9.1", {
      mensagem: `Campo 'motivo' obrigatório no passo 5 (${Object.keys(MOTIVOS_SESSAO).join(", ")}).`,
    });
  }
  const pedido = String(body.certificado ?? conversa.certId ?? "").trim();
  if (!pedido) {
    return _responder(req, res, conversa, 5, "9.1", {
      mensagem: "Campo 'certificado' obrigatório no passo 5 (id da session, profile_key ou CNPJ).",
    });
  }
  const sessao = sessions.procurarSession(pedido);
  if (!sessao) {
    return _responder(req, res, conversa, 5, "9.4", { mensagem: `Certificado '${pedido}' não encontrado.` });
  }

  const d         = sessao.data;
  const atualMs   = Date.parse(d.logged_in_at);
  const informado = Date.parse(body.logged_in_at);
  // Sem logged_in_at válido, o login morto é o que está na session agora (o que o cliente recebeu)
  const mortoMs   = Number.isFinite(informado) ? informado : (Number.isFinite(atualMs) ? atualMs : 0);
  const detalhe   = String(body.detalhe ?? "").slice(0, 500);
  const causa     = MOTIVOS_SESSAO[motivo] || motivo;

  Object.assign(conversa, {
    certId:     d.id,
    nome:       d.nome,
    ident:      sessions.identificacao(d),
    job:        null,
    entregue:   false,
    loginMorto: { certId: d.id, ms: mortoMs, logged_in_at: body.logged_in_at || d.logged_in_at || null, motivo },
  });

  // Já existe um login mais novo que o informado (outro cliente/operador renovou)
  if (_disponivel(conversa, d)) return _entregar(req, res, conversa, 5, sessao);

  // Invalida o login velho: "Sair com Segurança" no eCAC + session inativa
  let saida = null;
  if (d.status === "active" && Number.isFinite(atualMs) && atualMs <= mortoMs) {
    saida = await keepalive.sairComSeguranca(d);
    const fresco = sessions.lerSession(sessao.caminho) || d;
    if (fresco.logged_in_at === d.logged_in_at) {
      const agora = new Date().toISOString();
      fresco.status           = "inactive";
      fresco.last_verified_at = agora;
      fresco.error_message    = `Robô informou sessão expirada (${motivo}: ${causa})` + (detalhe ? ` — ${detalhe}` : "");
      fresco.sessao_expirada  = {
        motivo, detalhe, logged_in_at: d.logged_in_at, informado_em: agora,
        cliente: conversa.cliente, sair_com_seguranca: saida,
      };
      sessions.gravar(sessao.caminho, fresco);
    } else {
      // Um login novo foi gravado enquanto encerrávamos o velho
      const novo = sessions.procurarSession(d.id);
      if (novo && _disponivel(conversa, novo.data)) return _entregar(req, res, conversa, 5, novo);
    }
  }

  const atual = sessions.lerSession(sessao.caminho) || d;
  const bloq  = sessions.bloqueio(atual);
  if (bloq) return _responderIndisponivel(req, res, conversa, 5, bloq);

  conversa.job = loginManual.obterOuCriarJob(d.id, d.nome).job;
  loginManual.logJob(conversa.job,
    `[!] Cliente ${conversa.cliente} informou sessão expirada (${motivo}: ${causa}) do login ` +
    `${conversa.loginMorto.logged_in_at || "?"}` + (detalhe ? ` — ${detalhe}` : "") +
    (saida ? ` | Sair com Segurança: ${saida}` : ""));

  return _responder(req, res, conversa, 5, "5.1", {
    mensagem: `Sessão de '${d.nome}' (${motivo}) invalidada — login novo iniciado. Siga com o passo 3 até o 2.1.`,
    dados: {
      certificado:        _certificado(conversa),
      motivo,
      login_invalidado:   conversa.loginMorto.logged_in_at,
      sair_com_seguranca: saida,
      job_id:             conversa.job.id,
      modo:               conversa.job.modo || loginManual.modoLogin(),
      posicao_fila:       loginManual.posicaoNaFila(conversa.job),
    },
  });
}

function _encerrar(req, res, conversa) {
  _conversas.delete(conversa.id);
  const mensagem = conversa.entregue
    ? `Recebimento do cookie de '${conversa.nome}' confirmado — conversa encerrada.`
    : "Conversa encerrada sem entrega de cookie.";
  return _responder(req, res, conversa, 4, "4.1", { mensagem, dados: { cookie_recebido: conversa.entregue } });
}

// ── Rotas ─────────────────────────────────────────────────────────────────────

function handshake(req, res) {
  _limparExpiradas();
  const body = req.body && typeof req.body === "object" ? req.body : {};
  const id   = Number(body.id);

  if (![1, 2, 3, 4, 5].includes(id)) {
    return _responder(req, res, null, body.id ?? null, "9.1", {
      mensagem: "Campo 'id' obrigatório: 1 (abrir), 2 (pedir cookie), 3 (acompanhar descoberta), " +
                "4 (encerrar) ou 5 (sessão expirada no portal).",
    });
  }
  if (id === 1) return _abrir(req, res, body);

  if (!body.conversa_id) {
    return _responder(req, res, null, id, "9.1", {
      mensagem: "Campo 'conversa_id' obrigatório a partir do passo 2 (vem na resposta do passo 1).",
      proximo:  { id: 1 },
    });
  }
  const conversa = _conversas.get(String(body.conversa_id));
  if (!conversa) return _responder(req, res, null, id, "9.2");

  if (id === 2) return _pedirCookie(req, res, conversa, body);
  if (id === 3) return _acompanhar(req, res, conversa);
  if (id === 5) {
    return _sessaoExpirada(req, res, conversa, body).catch((e) => {
      console.error("[Handshake] Falha no passo 5:", e);
      if (!res.headersSent) _responder(req, res, conversa, 5, "9.6", { mensagem: `Falha ao registrar a sessão expirada: ${e.message}` });
    });
  }
  return _encerrar(req, res, conversa);
}

function protocolo(_req, res) {
  return res.json({ passos: PASSOS, codigos: CODIGOS, regras: REGRAS });
}

module.exports = { handshake, protocolo };
