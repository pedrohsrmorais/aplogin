"""
RPA Proc: a etapa final do RPA Proc Eletrônica (rpa_proc_eletronica) dentro do aplogin,
como um fluxo À PARTE — usa as sessões e o espelho do aplogin só para LEITURA.

  regras.py             regras de negócio portadas sem alteração (auditoria de serviços, datas)
  certificados_proc.py  nome de sessão (chave do banco) de cada certificado
  portal.py             operações na página (seletores do RPA), headless
  pdf.py                texto do PDF (fitz → pypdf → OCR)
  banco.py              cnpj_certificados (Postgres direto ou Supabase REST)
  executor.py           uma execução (fases Em Análise, Expirada, Cancelada, Ativa)
  agendador.py          liga/desliga, janela de horário, execução manual
  registro.py           eventos, execuções, resultados e cache
  rotas.py              /api/rpa-proc/...
"""
