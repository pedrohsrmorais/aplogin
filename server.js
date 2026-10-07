/**
 * pm2.config.js
 * =============
 * Configuração PM2 do eCAC Session Manager.
 *
 * Uso:
 *   pm2 start pm2.config.js        ← sobe / reinicia
 *   pm2 stop    ecac-session-api   ← para
 *   pm2 delete  ecac-session-api   ← remove do PM2
 *   pm2 logs    ecac-session-api   ← acompanha logs em tempo real
 *   pm2 monit                      ← painel de monitoramento
 */

module.exports = {
  apps: [
    {
      // ── Identidade ──────────────────────────────────────────────────
      name: "ecac-session-api",
      script: "server.js",

      // ── Instâncias ──────────────────────────────────────────────────
      // "1" mantém processo único — necessário porque o controller
      // guarda estado em memória (_renewingInProgress) e os scripts
      // Python usam a porta CDP 9222 (conflito se houver paralelo).
      instances: 1,
      exec_mode: "fork",

      // ── Reinício automático ──────────────────────────────────────────
      autorestart: true,
      watch: false,         // não reiniciar ao salvar arquivos
      max_restarts: 10,
      min_uptime: "10s",    // evita loop de crash imediato
      restart_delay: 3000,  // aguarda 3s entre tentativas

      // ── Limites de memória ───────────────────────────────────────────
      max_memory_restart: "300M",

      // ── Variáveis de ambiente ────────────────────────────────────────
      env: {
        NODE_ENV: "production",
        PORT: 3067,
      },
      env_development: {
        NODE_ENV: "development",
        PORT: 3067,
      },

      // ── Logs ──────────────────────────────────────────────────────────
      // PM2 já gerencia rotação; os logs do Python ficam em python/logs/
      out_file: "./logs/api-out.log",
      error_file: "./logs/api-error.log",
      merge_logs: true,
      log_date_format: "YYYY-MM-DD HH:mm:ss",

      // ── Sinais ────────────────────────────────────────────────────────
      kill_timeout: 5000,   // aguarda 5s para o processo terminar antes do SIGKILL
    },
  ],
};