#!/bin/sh
# Codex desktop includes a private Python distribution. Prefer it over the
# user's project environment. No installer, network bootstrap or shell eval.
set -eu
cd "$(dirname "$0")"
for python in "$HOME/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/bin/python3" \
              "$HOME/.local/share/labtender-mcp/bin/python" \
              "$(command -v python3 || true)"; do
  if [ -x "$python" ] && "$python" -I -B -c 'import sys; sys.exit(sys.version_info < (3,9))' 2>/dev/null; then
    exec "$python" -I -B ./launch.py
  fi
done
echo '未找到 Python 运行环境，请先在 Codex 桌面端启用本地运行环境，或使用看板的独立安装方式。' >&2
exit 1
