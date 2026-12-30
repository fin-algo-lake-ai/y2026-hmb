#!/usr/bin/env bash
# launch__install_harness_cli_version.sh — установка CLI харнеса фиксированной версии.
#
# Запуск (Windows Git Bash и Ubuntu одинаково):
#   bash launch__install_harness_cli_version.sh claude 2.1.301
#   bash launch__install_harness_cli_version.sh opencode 2.4.4
#   bash launch__install_harness_cli_version.sh --list
#
# Установка — через npm (нужны node и npm), поэтому одна и та же команда на обеих
# ОС. Список поддерживаемых версий фиксированный — только версии, проверенные на
# живых прогонах HMB (воспроизводимость серий); для эксперимента — флаг --any.
# zcode скриптом не ставится: его версия управляется приложением ZCode.
#
# Версию харнеса в журнал пишет сам runner (snapshot_versions -> колонка cli).

set -euo pipefail
cd "$(dirname "$0")"

CLAUDE_PKG="@anthropic-ai/claude-code"
OPENCODE_PKG="opencode-ai"
CLAUDE_VERSIONS="2.1.301"     # проверена: claude-лег + batch mode (2026-12)
OPENCODE_VERSIONS="2.4.4"     # проверена: batch mode, docs/batch-mode-design.md

usage() {
    cat <<'USAGE'
Использование:
  launch__install_harness_cli_version.sh <claude|opencode> <версия> [--any]
  launch__install_harness_cli_version.sh --list

Примеры:
  launch__install_harness_cli_version.sh claude 2.1.301
  launch__install_harness_cli_version.sh opencode 2.4.4

--any — поставить версию вне проверенного списка (для экспериментов).
USAGE
}

list_versions() {
    cat <<LIST
Поддерживаемые версии (проверены на живых прогонах HMB):
  claude:   $CLAUDE_VERSIONS
  opencode: $OPENCODE_VERSIONS
  zcode:    — скриптом не ставится: версия управляется приложением ZCode.
            Windows: приложение ZCode (zcode.cjs внутри него).
            Ubuntu:  нужен бинарник \`zcode\` в PATH — наличие проверяй
            launch__check_current_env.sh; scripted-установки нет.
LIST
}

if [ "${1:-}" = "--list" ]; then list_versions; exit 0; fi
if [ "${1:-}" = "--help" ] || [ "${1:-}" = "-h" ]; then usage; exit 0; fi

harness=${1:-}
case "$harness" in
    claude)
        pkg=$CLAUDE_PKG; bin=claude; versions=$CLAUDE_VERSIONS
        [ $# -ge 2 ] || { usage; exit 2; } ;;
    opencode)
        pkg=$OPENCODE_PKG; bin=opencode; versions=$OPENCODE_VERSIONS
        [ $# -ge 2 ] || { usage; exit 2; } ;;
    zcode)
        cat <<'ZCODE'
zcode скриптом не устанавливается: у него нет независимого CLI-пакета,
версия фиксируется приложением ZCode (Windows) или поставляемым бинарником.
Windows: поставь приложение ZCode с сайта z.ai; runner сам найдёт
  node + <LOCALAPPDATA>/Programs/ZCode/resources/glm/zcode.cjs.
Ubuntu: положи бинарник `zcode` в PATH (см. доку харнеса) и проверь:
  launch__check_current_env.sh
Затем задай модель: /model в ZCode (или defaultModelSelection в
~/.zcode/v2/provider_config.json) — иначе run_batch --agent zcode откажется.
ZCODE
        exit 1 ;;
    *) usage; exit 2 ;;
esac

version=$2
any=0
[ "${3:-}" = "--any" ] && any=1

# Whitelist проверенных версий; --any снимает ограничение (для сравнения версий).
case " $versions " in
    *" $version "*)
        ;;
    *)
        if [ "$any" -eq 1 ]; then
            echo "ВНИМАНИЕ: версия $harness $version вне проверенного списка ($versions) — ставлю по --any."
        else
            echo "error: версия $harness $version не входит в проверенный список: $versions" >&2
            echo "       (для эксперимента добавь флаг --any; для серии используй проверенную)" >&2
            exit 1
        fi
        ;;
esac

# Preflight: node и npm.
command -v node >/dev/null 2>&1 || { echo "error: node не найден в PATH" >&2
    echo "  Ubuntu: curl -fsSL https://raw.githubusercontent.com/nvm-sh/nvm/master/install.sh | bash; nvm install --lts" >&2
    echo "  Windows: установщик с https://nodejs.org" >&2; exit 1; }
command -v npm >/dev/null 2>&1 || { echo "error: npm не найден в PATH (ставится вместе с node)" >&2; exit 1; }

echo "Ставлю $pkg@$version (npm install -g)..."
if ! npm install -g "${pkg}@${version}"; then
    echo "error: npm install завершился с ошибкой (код $?)" >&2
    echo "  EACCES на Ubuntu: ставь через nvm или настрой npm-префикс без sudo," >&2
    echo "  либо повтори с sudo npm install -g (не рекомендовано)." >&2
    exit 1
fi

# Верификация: бинарник в PATH и версия совпадает.
command -v "$bin" >/dev/null 2>&1 || { echo "error: $bin не появился в PATH — проверь npm-бин-каталог" >&2; exit 1; }
actual=$("$bin" --version 2>&1 | head -1)
if printf '%s' "$actual" | grep -q "$version"; then
    echo "OK: $bin --version -> $actual"
else
    echo "error: версия не совпала: ждали $version, получили '$actual'" >&2
    exit 1
fi

echo
echo "Памятка:"
echo "  - версия зафиксирована в snapshot/journal самим runner'ом (колонка cli);"
if [ "$harness" = "claude" ]; then
    echo "  - чтобы версию не сдвинуло автообновление, задай DISABLE_AUTOUPDATER=1"
    echo "    в окружении/настройках (runner уже ставит её на время каждого прогона);"
fi
echo "  - проверка машины целиком: bash launch__check_current_env.sh"
