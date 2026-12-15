#!/bin/bash
# ReelsClipper: установка на macOS одним скриптом (A6).
#
# Запуск из Терминала в любой папке проекта:
#     bash scripts/install.sh               # всё
#     bash scripts/install.sh --no-scheduler --no-app
#
# Что делает: ставит Homebrew-пакеты uv и ffmpeg (если их нет), uv sync,
# ReelsClipper.app в ~/Applications (reelsclipper app install) и автозапуск публикатора
# (reelsclipper scheduler install). Повторный запуск безопасен. Ollama и ключи не трогает.
set -euo pipefail

NO_APP=0
NO_SCHEDULER=0
for arg in "$@"; do
  case "$arg" in
    --no-app) NO_APP=1 ;;
    --no-scheduler) NO_SCHEDULER=1 ;;
    *) echo "Неизвестный флаг: $arg" >&2; exit 2 ;;
  esac
done

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
[ -f pyproject.toml ] || { echo "Не нашёл pyproject.toml в $ROOT" >&2; exit 1; }
[ "$(uname -s)" = "Darwin" ] || { echo "Скрипт для macOS. Для Windows: scripts\\install.ps1" >&2; exit 1; }

# Из Терминала Homebrew может быть вне PATH (Apple Silicon: /opt/homebrew).
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"

have() { command -v "$1" >/dev/null 2>&1; }

need_brew() {
  have brew || { echo "Нет Homebrew. Поставь его с https://brew.sh и запусти скрипт ещё раз." >&2; exit 1; }
}

ensure() {  # ensure КОМАНДА ПАКЕТ
  if have "$1"; then
    echo "$1 уже установлен"
    return
  fi
  need_brew
  echo "Ставлю $2 через Homebrew..."
  brew install "$2"
  have "$1" || { echo "$2 установлен, но $1 не виден в PATH. Открой новый Терминал и запусти скрипт ещё раз." >&2; exit 1; }
}

ensure uv uv
ensure ffmpeg ffmpeg
have git || echo "Предупреждение: git не найден, окно не сможет обновляться кнопкой «Обновить» (xcode-select --install)." >&2

echo "uv sync..."
uv sync --locked

[ "$NO_APP" = 1 ] || uv run reelsclipper app install
[ "$NO_SCHEDULER" = 1 ] || uv run reelsclipper scheduler install

uv run reelsclipper doctor || echo "doctor нашёл замечания: см. вывод выше." >&2
echo "Готово. Открой ReelsClipper через Spotlight."
