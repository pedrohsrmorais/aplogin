"""
teste_studio_varejo.py
======================
Dispara o login do Studio Varejo (session ID 8) via API e aguarda a session ficar ativa.

Uso:
    python teste/teste_studio_varejo.py

O que acontece:
    1. Chama POST /api/sessions/8/renovar  → API inicia o Chrome e faz o login
    2. Faz polling em GET /api/sessions/8  → aguarda status = "active"
    3. Exibe resumo com total de cookies salvos
"""

import sys
from pathlib import Path

# Garante que o helper seja encontrado mesmo rodando da raiz do projeto
sys.path.insert(0, str(Path(__file__).parent))
import api_helper as api

SESSION_ID = 8
NOME       = "Studio Varejo"


def main():
    print("=" * 55)
    print(f"  Teste de login — {NOME} (session {SESSION_ID})")
    print("=" * 55)

    # 1. Dispara a renovação
    ok = api.disparar_renovacao(SESSION_ID)
    if not ok:
        print("  ✗ API não aceitou o disparo de renovação. Servidor está rodando?")
        sys.exit(1)

    # 2. Aguarda a session ficar ativa
    resultado = api.aguardar_sessao_ativa(SESSION_ID)

    # 3. Exibe resumo
    api.exibir_resumo(NOME, SESSION_ID, resultado)

    sys.exit(0 if resultado else 1)


if __name__ == "__main__":
    main()