#!/usr/bin/env bash
# launch__check_current_env.sh — диагностика машины перед серией HMB-тестов.
#
# Запуск:
#   Windows (Git Bash):  bash launch__check_current_env.sh
#   Ubuntu:              ./launch__check_current_env.sh
#
# Проверяет: python и зависимости, журнал (не открыт ли в Excel), место на
# диске, CLI харнесов (claude / opencode / zcode) и их конфиги под GLM, квоту
# z.ai, git-дерево, и в конце — verifier'ы (sanity, самый долгий блок, идёт с
# живым «проверяю: <task»). Итог — списки [XX] «чинить» и [!!] «обратить
# внимание»; код выхода 1, если есть [XX].
#
# Скрипт только читает: ничего не устанавливает, .env не открывает (см. AGENTS.md).

set -u
cd "$(dirname "$0")"   # корень репозитория, откуда бы скрипт ни запустили

# Python-снипеты ниже печатают русский текст: форсируем UTF-8 stdout
# (на Windows python по умолчанию отдаёт кодовую страницу консоли -> кракозябры).
export PYTHONUTF8=1

WARNS=(); FIXES=()
ok()  { printf '  [OK] %s\n' "$1"; }
warn(){ printf '  [!!] %s\n' "$1"; WARNS+=("$1"); }
fix() { printf '  [XX] %s\n' "$1"; FIXES+=("$1"); }
hdr() { printf '\n== %s ==\n' "$1"; }

is_windows() { case "$(uname -s)" in MINGW*|MSYS*|CYGWIN*) return 0;; *) return 1;; esac; }

# Разбор строк вида "TAG|сообщение" от python-снипетов в счётчики.
flush_verdicts() {
    local line tag msg
    [ -n "$1" ] || return 0
    while IFS= read -r line; do
        [ -n "$line" ] || continue
        tag=${line%%|*}; msg=${line#*|}
        case "$tag" in
            OK)   ok "$msg";;
            WARN) warn "$msg";;
            FIX)  fix "$msg";;
        esac
    done <<< "$1"
}

# ---------------------------------------------------------------- #
hdr "Система и python"

printf '  платформа : %s (%s)\n' "$(uname -s)" "$(uname -m)"
printf '  репо      : %s\n' "$(pwd)"

PY=""
if command -v python >/dev/null 2>&1 && python -c "" 2>/dev/null; then PY=python
elif command -v python3 >/dev/null 2>&1 && python3 -c "" 2>/dev/null; then PY=python3
else fix "python не найден в PATH (нужен 3.9+)"; fi

if [ -n "$PY" ]; then
    pver=$("$PY" -c "import sys; print('.'.join(map(str, sys.version_info[:3])))")
    if "$PY" -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)" 2>/dev/null; then
        ok "python $pver ($PY) — 3.9+"
    else
        fix "python $pver ($PY) — нужен 3.9+"
    fi
    if "$PY" -c "import yaml, openpyxl" 2>/dev/null; then
        ok "зависимости: PyYAML + openpyxl на месте"
    else
        fix "нет PyYAML/openpyxl: pip install pyyaml openpyxl"
    fi
fi

# ---------------------------------------------------------------- #
hdr "Диск и журнал"

kb=$(df -Pk . 2>/dev/null | awk 'NR==2 {print $4}')
if [ -n "$kb" ] && [ "$kb" -gt 0 ] 2>/dev/null; then
    gb=$(( kb / 1048576 ))
    if [ "$gb" -lt 10 ]; then
        fix "на диске с репо свободно ~${gb} ГБ (<10) — почисти перед серией"
    else
        ok "свободно на диске ~${gb} ГБ"
    fi
else
    warn "не удалось оценить свободное место (df)"
fi

WS_DIR=../y2026-hmb-workspaces
if [ -d "$WS_DIR" ]; then
    n_ws=$(find "$WS_DIR" -maxdepth 1 -mindepth 1 -type d 2>/dev/null | wc -l)
    sz_ws=$(du -sh "$WS_DIR" 2>/dev/null | cut -f1)
    ok "workspaces: $n_ws каталогов, ${sz_ws:-?} (можно почистить старые)"
else
    ok "каталог workspaces ещё не создан — будет создан при первом прогоне"
fi

if [ -n "$PY" ]; then
    jout=$("$PY" - <<'PYEOF'
import os
try:
    with open(os.path.join("results", "journal.xlsx"), "r+b"):
        pass
    print("OK|журнал results/journal.xlsx доступен для записи")
except PermissionError:
    print("FIX|журнал results/journal.xlsx ЗАБЛОКИРОВАН (скорее всего открыт в Excel) — закрой его")
except FileNotFoundError:
    print("OK|results/journal.xlsx ещё нет — будет создан при первом прогоне")
PYEOF
)
    flush_verdicts "$jout"
fi

# ---------------------------------------------------------------- #
hdr "Харнес claude (GLM через z.ai)"

if command -v claude >/dev/null 2>&1; then
    ok "claude CLI: $(claude --version 2>/dev/null | head -1)"
    cout=$("$PY" - <<'PYEOF'
import json, os, pathlib
def env_block():
    p = pathlib.Path.home() / ".claude" / "settings.json"
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return d.get("env") or {}
    except Exception:
        return {}
env = env_block()
def get(k):
    if os.environ.get(k):
        return os.environ[k], "env"
    if env.get(k):
        return env[k], "settings.json"
    return None, None
base, sb = get("ANTHROPIC_BASE_URL")
tok, st = get("ANTHROPIC_AUTH_TOKEN")
if base and "z.ai" in base:
    print(f"OK|ANTHROPIC_BASE_URL={base} ({sb}) — claude идёт в z.ai")
elif base:
    print(f"WARN|ANTHROPIC_BASE_URL={base} ({sb}) — это не z.ai: GLM-прогоны через claude пойдут не туда")
else:
    print("FIX|ANTHROPIC_BASE_URL не задан (env и ~/.claude/settings.json) — claude пойдёт в настоящий Anthropic вместо GLM")
if tok:
    print(f"OK|ANTHROPIC_AUTH_TOKEN задан ({st}), хвост ...{tok[-4:]}")
else:
    print("FIX|ANTHROPIC_AUTH_TOKEN не задан — claude не сможет ходить в z.ai")
for k in ("ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL",
          "ANTHROPIC_DEFAULT_HAIKU_MODEL"):
    v, s = get(k)
    if v:
        print(f"OK|алиас {k.replace('ANTHROPIC_DEFAULT_', '').lower()} -> {v} ({s})")
    else:
        print(f"WARN|алиас {k} не задан — обращение к слоту не смаппено на GLM")
PYEOF
)
    flush_verdicts "$cout"
else
    fix "claude CLI не найден в PATH — поставь нужную версию: bash launch__install_harness_cli_version.sh claude <версия>"
fi

# ---------------------------------------------------------------- #
hdr "Харнес opencode (GLM через z.ai-провайдера)"

OC_CFG="${OPENCODE_CONFIG:-$HOME/.config/opencode/opencode.json}"
if command -v opencode >/dev/null 2>&1; then
    ok "opencode CLI: $(opencode --version 2>/dev/null | head -1)"
    omodels=$(opencode models 2>/dev/null)
    ototal=$(printf '%s\n' "$omodels" | grep -c . || true)
    oglm=$(printf '%s\n' "$omodels" | grep -ci glm || true)
    if [ "$ototal" -eq 0 ] 2>/dev/null; then
        fix "opencode models пуст — CLI не отвечает, серию не начинать"
    elif [ "$oglm" -eq 0 ]; then
        warn "в \`opencode models\` нет GLM ($ototal моделей, все чужие) — z.ai-провайдер не подключён: opencode auth login; run_batch --agent opencode с GLM не поедет"
    else
        ok "GLM в opencode есть ($oglm из $ototal моделей) — z.ai-провайдер подключён"
    fi
    if [ -f "$OC_CFG" ]; then
        ok "конфиг opencode: $OC_CFG"
    else
        warn "конфиг opencode не найден: $OC_CFG — модель по умолчанию не задана (для серии не критично: run_batch всегда передаёт --models)"
    fi
else
    fix "opencode CLI не найден в PATH — поставь нужную версию: bash launch__install_harness_cli_version.sh opencode <версия>"
fi

# ---------------------------------------------------------------- #
hdr "Харнес zcode"

ZCODE_PRESENT=0
if is_windows; then
    zc_cjs=""
    if [ -n "${LOCALAPPDATA:-}" ]; then
        zc_cjs=$(cygpath -u "$LOCALAPPDATA/Programs/ZCode/resources/glm/zcode.cjs" 2>/dev/null \
                 || printf '%s' "$LOCALAPPDATA/Programs/ZCode/resources/glm/zcode.cjs")
    fi
    if [ -n "$zc_cjs" ] && [ -f "$zc_cjs" ] && command -v node >/dev/null 2>&1; then
        ZCODE_PRESENT=1
        ok "zcode (Windows): node + $zc_cjs"
        zver=$(node "$zc_cjs" version 2>/dev/null | head -1)
        if [ -n "$zver" ]; then
            ok "zcode версия: $zver"
        else
            warn "версию zcode снять не удалось (node $zc_cjs version молчит) — версия фиксируется приложением ZCode"
        fi
    elif command -v zcode >/dev/null 2>&1; then
        ZCODE_PRESENT=1
        ok "zcode CLI: $(command -v zcode) ($(zcode version 2>/dev/null | head -1))"
    else
        warn "zcode не найден: ни node+$ZCODE_CJS, ни zcode в PATH (установлено ли приложение ZCode?)"
    fi
else
    if command -v zcode >/dev/null 2>&1; then
        ZCODE_PRESENT=1
        ok "zcode CLI: $(command -v zcode) ($(zcode version 2>/dev/null | head -1))"
    else
        warn "zcode CLI не найден в PATH — лег zcode на этой машине не поедет (проверь, есть ли Linux-сборка ZCode)"
    fi
fi

if [ -n "$PY" ]; then
    zout=$("$PY" - <<'PYEOF'
import json, pathlib
p = pathlib.Path.home() / ".zcode" / "v2" / "provider_config.json"
try:
    d = json.loads(p.read_text(encoding="utf-8"))
except FileNotFoundError:
    print(f"WARN|конфиг ZCode не найден: {p}")
    raise SystemExit
except (OSError, ValueError) as e:
    print(f"WARN|конфиг ZCode не читается: {p} ({e})")
    raise SystemExit
sel = (d.get("config") or {}).get("defaultModelSelection") or {}
if sel.get("modelId"):
    out = f"{sel.get('providerId', '?')}/{sel['modelId']}"
    lvl = (sel.get("options") or {}).get("reasoningLevel")
    if lvl:
        out += f" (effort {lvl})"
    print(f"OK|модель zcode по умолчанию: {out}")
else:
    print("WARN|модель zcode не задана (defaultModelSelection пуст) — run_batch --agent zcode откажется; задай /model в ZCode")
PYEOF
)
    flush_verdicts "$zout"
fi

# ---------------------------------------------------------------- #
hdr "Квота z.ai (гейт перед серией)"

ZAI="${HMB_ZAI_USAGE:-}"
if [ -z "$ZAI" ]; then
    for c in ./check_zai_usage.py ../check_zai_usage.py; do
        if [ -f "$c" ]; then ZAI="$c"; break; fi
    done
fi
if [ -z "$ZAI" ] || [ ! -f "$ZAI" ]; then
    warn "check_zai_usage.py не найден (./, ../ или \$HMB_ZAI_USAGE) — гейт квоты недоступен; скопируй его рядом с репо на хосте серии"
else
    qout=$("$PY" "$ZAI" --min 25 2>&1); qrc=$?
    printf '%s\n' "$qout" | head -6 | sed 's/^/    /'
    case "$qrc" in
        0) ok "квота z.ai: гейт --min 25 пройден" ;;
        1) fix "квота z.ai ниже 25% в 5ч-окне — дождись reset (время в выводе выше) или стартуй в off-peak" ;;
        *) warn "check_zai_usage завершился с кодом $qrc (нет ключа / сеть / формат) — гейт квоты не сработал" ;;
    esac
fi

# ---------------------------------------------------------------- #
hdr "Git-дерево"

if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    n_mod=$(git status --porcelain 2>/dev/null | wc -l)
    sb=$(git status -sb 2>/dev/null | head -1)
    if [ "$n_mod" -gt 0 ]; then
        warn "незакоммиченных изменений: $n_mod ($sb) — для переноса на Ubuntu-хост закоммить и запушь"
    else
        ok "рабочее дерево чистое ($sb)"
    fi
    case "$sb" in
        *behind*) warn "ветка отстаёт от remote — сделай pull перед серией" ;;
    esac
else
    warn "каталог не является git-репозиторием"
fi

# ---------------------------------------------------------------- #
hdr "Verifier'ы (sanity) — самый долгий блок (~1.5 мин)"

if [ -n "$PY" ]; then
    # sanity молчит, пока задача не проверена; чтобы показать «какой таск
    # начали проверять», снимаем список задач заранее (`list`, 1-я колонка)
    # и печатаем «проверяю: X» до прихода PASS-строки самой задачи.
    mapfile -t sanity_tasks < <("$PY" -m hmb_runner list 2>/dev/null | awk 'NR>1 && NF {print $1}')
    if [ "${#sanity_tasks[@]}" -eq 0 ]; then
        fix "не удалось снять список задач (`list` пуст) — sanity пропущен"
    else
        printf '  задач: %d\n' "${#sanity_tasks[@]}"
        printf '  проверяю: %s\n' "${sanity_tasks[0]}"
        snext=1
        sfail=0
        src=""
        while IFS= read -r sline; do
            case "$sline" in
                RC=*) src=${sline#RC=}; continue ;;   # маркер кода выхода от обёртки
                "") continue ;;
            esac
            printf '    %s\n' "$sline"
            if [[ $sline == SANITY* ]]; then
                if [[ $sline == *FAIL* ]]; then
                    sfail=$((sfail + 1))
                fi
                if [ "$snext" -lt "${#sanity_tasks[@]}" ]; then
                    printf '  проверяю: %s\n' "${sanity_tasks[$snext]}"
                    snext=$((snext + 1))
                fi
            fi
        done < <("$PY" -m hmb_runner sanity --all 2>&1; printf 'RC=%s\n' "$?")
        if [ -n "$src" ] && [ "$src" -ne 0 ]; then
            fix "sanity --all упал (код $src) — verifier'ы или эталоны сломаны, серию не начинать"
        fi
        if [ "$sfail" -gt 0 ]; then
            fix "sanity: FAIL на $sfail задачах (строки выше) — verifier'ы или эталоны сломаны"
        elif [ "$src" = "0" ]; then
            ok "sanity --all прошёл (${#sanity_tasks[@]} задач)"
        fi
    fi
fi

# ---------------------------------------------------------------- #
hdr "ИТОГ"

printf '  проблем [XX]: %d, замечаний [!!]: %d\n' "${#FIXES[@]}" "${#WARNS[@]}"
if [ "${#FIXES[@]}" -gt 0 ]; then
    printf '  ЧИНИТЬ (серию не начинать, пока не исправлено):\n'
    i=1; for f in "${FIXES[@]}"; do printf '    %d) %s\n' "$i" "$f"; i=$((i + 1)); done
fi
if [ "${#WARNS[@]}" -gt 0 ]; then
    printf '  ОБРАТИТЬ ВНИМАНИЕ:\n'
    i=1; for w in "${WARNS[@]}"; do printf '    %d) %s\n' "$i" "$w"; i=$((i + 1)); done
fi
if [ "${#FIXES[@]}" -eq 0 ]; then
    printf '  Критичных проблем нет — можно стартовать серию.\n'
fi

if [ "${#FIXES[@]}" -gt 0 ]; then exit 1; fi
exit 0
