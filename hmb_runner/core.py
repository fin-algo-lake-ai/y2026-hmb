"""Общие функции hmb_runner (v0): ручной режим (run_manual) и headless CLI (run_cli)."""

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TASKS_DIR = ROOT / "tasks"
RESULTS_DIR = ROOT / "results"
WORKSPACES_DIR = ROOT.parent / "y2026-hmb-workspaces"  # рядом с репой, вне её
JOURNAL = RESULTS_DIR / "journal.xlsx"
EXTENSION_ID = "anthropic.claude-code"
RUN_META_FILE = ".hmb-run.json"     # метаданные прогона внутри workspace
CLI_SESSION_FILE = ".hmb-session.jsonl"  # stream-json лог сессии CLI (артефакт)
CLI_EXPORT_FILE = ".hmb-export.json"    # opencode session export (артефакт)
WS_TS_FORMAT = "%Y%m%dT%H%M%S"  # в имени workspace: без двоеточий, сортируется как время
WS_NAME_RE = re.compile(r"^(\d{8}T\d{6})-(.+)$")
ZCODE_PROVIDER_CONFIG = Path.home() / ".zcode" / "v2" / "provider_config.json"
ZCODE_CJS = (Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
             / "Programs" / "ZCode" / "resources" / "glm" / "zcode.cjs")
OPENCODE_CONFIG = Path(os.environ.get("OPENCODE_CONFIG")
                       or Path.home() / ".config" / "opencode" / "opencode.json")


def opencode_default_model():
    """Модель по умолчанию opencode — ключ "model" глобального конфига
    ("provider/model"; путь переопределяется переменной OPENCODE_CONFIG).

    Возвращает строку или None, если не задана.
    """
    try:
        cfg = json.loads(OPENCODE_CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    m = cfg.get("model")
    return str(m) if m else None


def zcode_default_model():
    """Модель по умолчанию ZCode — из его конфига (задаётся в GUI/TUI, /model).

    У headless `zcode -p` флага --model нет, модель фиксируется в конфиге.
    Возвращает "providerId/modelId (effort X)" или None, если не задана.
    """
    try:
        cfg = json.loads(ZCODE_PROVIDER_CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    sel = (cfg.get("config") or {}).get("defaultModelSelection") or {}
    if not sel.get("modelId"):
        return None
    out = f"{sel.get('providerId', '?')}/{sel['modelId']}"
    lvl = (sel.get("options") or {}).get("reasoningLevel")
    return f"{out} (effort {lvl})" if lvl else out


def die(msg, code=1):
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(code)


def check_journal_writable():
    """Ранняя проверка перед любой командой: файл журнала не заблокирован на запись
    (например, открыт в Excel — иначе save упадёт с PermissionError в конце прогона).
    """
    if not JOURNAL.exists():
        return
    try:
        with open(JOURNAL, "r+b"):
            pass
    except PermissionError:
        die(f"файл журнала заблокирован на запись (скорее всего, открыт в Excel):\n"
            f"  {JOURNAL}\n"
            f"  закрой его и повтори команду")


def now_utc():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def host_name():
    """Имя машины, где выполняется прогон (до первой точки, в нижнем регистре)."""
    return socket.gethostname().split(".")[0].lower()


def load_yaml(path):
    try:
        import yaml
    except ImportError:
        die("нужен PyYAML: pip install pyyaml")
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def find_task(task_id):
    """Возвращает (каталог задачи, конфиг task.yaml)."""
    for cfg_path in sorted(TASKS_DIR.glob("*/*/task.yaml")):
        cfg = load_yaml(cfg_path)
        if cfg.get("id") == task_id:
            return cfg_path.parent, cfg
    die(f"задача не найдена: {task_id} (см. `python -m hmb_runner list`)")


def all_tasks():
    return [load_yaml(p) for p in sorted(TASKS_DIR.glob("*/*/task.yaml"))]


def _run(cmdline, timeout=20):
    exe = shutil.which(cmdline[0])
    if not exe:
        return None
    try:
        r = subprocess.run([exe, *cmdline[1:]], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout,
                           stdin=subprocess.DEVNULL)
    except Exception:
        return None
    return (r.stdout or "").strip().splitlines()



def snapshot_versions():
    """Снимок версий: расширение / VSCode / CLI (claude, zcode, opencode) / python."""
    ext_ver = None
    for ln in _run(["code", "--list-extensions", "--show-versions"]) or []:
        if ln.lower().startswith(EXTENSION_ID.lower() + "@"):
            ext_ver = ln.split("@", 1)[1].strip()
    vlines = _run(["code", "--version"])
    claude = _run(["claude", "--version"])
    versions = {
        "captured_utc": now_utc(),
        "extension": ext_ver or "not found",
        "vscode": vlines[0] if vlines else "not found",
        "cli": claude[0] if claude else "not found",
        "python": sys.version.split()[0],
    }
    zc = _run(["zcode", "version"])
    if zc:
        versions["zcode_cli"] = zc[0]
        zm = zcode_default_model()
        if zm:
            versions["zcode_model"] = zm
    oc = _run(["opencode", "--version"])
    if oc:
        versions["opencode_cli"] = oc[0]
        om = opencode_default_model()
        if om:
            versions["opencode_model"] = om
    return versions


def _fresh_workspace(ws, task_dir):
    if ws.exists():
        shutil.rmtree(ws)
    if (task_dir / "env").exists():
        shutil.copytree(task_dir / "env", ws)
    else:
        ws.mkdir(parents=True)


def workspace_dir(task_id):
    """Каталог нового прогона: y2026-hmb-workspaces/<таймстемп>-<task-id> (локальное время, до секунды)."""
    return WORKSPACES_DIR / f"{datetime.now().strftime(WS_TS_FORMAT)}-{task_id}"


def latest_workspace(task_id):
    """Самый свежий workspace задачи по таймстемпу в имени; None, если нет.

    Понимает и старое имя без таймстемпа (<task-id>), считая его самым старым.
    """
    if not WORKSPACES_DIR.exists():
        return None
    candidates = []
    for p in WORKSPACES_DIR.iterdir():
        if not p.is_dir():
            continue
        m = WS_NAME_RE.match(p.name)
        if m and m.group(2) == task_id:
            candidates.append((m.group(1), p))
        elif p.name == task_id:  # старое имя без таймстемпа
            candidates.append(("", p))
    return max(candidates)[1] if candidates else None


def usage_checkpoint():
    """Пауза перед стартом задания: пользователь фиксирует расход (токены,
    кредиты, стоимость), чтобы после теста вычислить разницу.

    В неинтерактивном запуске (stdin не tty) пауза пропускается.
    """
    if not (sys.stdin and sys.stdin.isatty()):
        print("(stdin не tty — пауза фиксации расхода пропущена)")
        return
    print("чекпоинт расхода: запишите текущие показатели агента —")
    print("  токены / кредиты / стоимость (и номер запроса),")
    try:
        input("  затем нажмите Enter для продолжения ")
    except EOFError:  # stdin закрыт (скриптовый запуск с псевдо-tty)
        print("  (ввод недоступен — пауза фиксации расхода пропущена)")
    print()


def start_task(task_id, force=False):
    """Ручной прогон (run_manual): workspace + промпт для панели VSCode."""
    task_dir, cfg = find_task(task_id)
    ws = workspace_dir(task_id)
    if ws.exists() and not force:
        die(f"workspace уже существует: {ws}\n"
            "  (два старта в одну секунду? для пересоздания — `run_manual --force`)")
    _fresh_workspace(ws, task_dir)
    versions = snapshot_versions()
    meta = {"task_id": task_id, "started_utc": now_utc(), "host": host_name(),
            "versions": versions, "model": None, "mode": "manual"}
    (ws / RUN_META_FILE).write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    prompt = (cfg.get("prompt") or "").rstrip() + "\n"
    (ws / "_prompt.txt").write_text(prompt, encoding="utf-8")

    print(f"workspace : {ws}")
    print(f"задача    : {task_id} [{cfg.get('category')} / {cfg.get('difficulty')}, "
          f"лимит {cfg.get('time_limit_min')} мин]")
    print(f"версии    : ext {versions['extension']} | vscode {versions['vscode']} | "
          f"cli {versions['cli']}")
    print(f"открыть   : code \"{ws}\"")
    print()
    print("промпт для панели Claude Code (также сохранён в _prompt.txt):")
    print("-" * 70)
    sys.stdout.write(prompt)
    print("-" * 70)
    print()
    print(f"проверка после завершения: python -m hmb_runner verify {task_id}")
    print()
    usage_checkpoint()


def _parse_session(path):
    """Читает stream-json лог сессии CLI; возвращает metrics из финального
    события type="result" (последнего в логе; {} если его нет).

    Два формата: claude (assistant/user/result с snake_case-полями) и zcode
    (model.streaming/tool.updated/turn.*; финальный result с usage, где есть
    modelRequestCount; модель/длительность — из turn.started/turn.completed).
    terminal_reason берётся как есть (причина завершения, если CLI её отдал).
    """
    metrics = {}
    if not path.exists():
        return metrics
    zc = {}  # накопитель zcode: модель/длительность/статус из turn.*
    oc = {}  # накопитель opencode: счётчики из step_finish/text/error
    for ln in path.read_text(encoding="utf-8", errors="replace").splitlines():
        ln = ln.strip()
        if not ln:
            continue
        try:
            obj = json.loads(ln)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        t = obj.get("type")
        if t == "turn.started":
            sel = ((obj.get("payload") or {}).get("intent") or {}).get("modelSelection") or {}
            if sel.get("modelId"):
                m = "%s/%s" % (sel.get("providerId", "?"), sel["modelId"])
                lvl = (sel.get("options") or {}).get("reasoningLevel")
                if lvl:
                    m += " (effort %s)" % lvl
                zc["model"] = m
        elif t == "turn.completed":
            p = obj.get("payload") or {}
            zc.update(duration_ms=p.get("duration"),
                      num_turns=p.get("historyRoundCount"),
                      terminal_reason=p.get("resultType"),
                      is_error=p.get("resultType") not in (None, "success"))
        elif t in ("step_start", "step_finish", "tool_use", "text", "reasoning", "error"):
            # opencode (`opencode run --format json`): события {type, timestamp,
            # sessionID, part}; типы не пересекаются с claude/zcode
            if not oc.get("session_id") and obj.get("sessionID"):
                oc["session_id"] = obj["sessionID"]  # первый = родительская сессия
            ts = obj.get("timestamp")
            if ts:
                if oc.get("t_first") is None:
                    oc["t_first"] = ts
                oc["t_last"] = ts
            if t == "step_finish":
                oc["num_turns"] = oc.get("num_turns", 0) + 1
                p = obj.get("part") or {}
                tok = p.get("tokens") or {}
                cache = tok.get("cache") or {}
                # сумма по шагам (fallback; точный итог сессии приходит из
                # session export — см. _enrich_metrics_opencode)
                s = oc.setdefault("tok_sum", {})
                for k, v in (("input", tok.get("input")),
                             ("output", tok.get("output")),
                             ("reasoning", tok.get("reasoning")),
                             ("cache_read", cache.get("read")),
                             ("cache_write", cache.get("write"))):
                    if v:
                        s[k] = s.get(k, 0) + v
                if p.get("cost") is not None:
                    oc["cost_usd"] = round((oc.get("cost_usd") or 0) + p["cost"], 4)
            elif t == "text":
                txt = ((obj.get("part") or {}).get("text") or "").strip()
                if txt:
                    oc["result_text"] = txt
            elif t == "error":
                err = obj.get("error") or {}
                oc["terminal_reason"] = ((err.get("data") or {}).get("message")
                                         or err.get("name") or str(err))
                oc["is_error"] = True
        elif t == "result":
            u = obj.get("usage") or {}
            if "modelRequestCount" in u:  # zcode
                zc.setdefault("num_turns", u.get("modelRequestCount"))
                dur = zc.get("duration_ms")
                metrics = {
                    "session_id": obj.get("sessionId"),
                    "subtype": None,
                    "is_error": zc.get("is_error"),
                    "num_turns": zc.get("num_turns"),
                    "duration_sec": round(dur / 1000, 1) if dur is not None else None,
                    "api_sec": None,
                    "cost_usd": None,
                    # zcode эти поля в лог не отдаёт
                    "ttft_ms": None,
                    "inference_geo": None,
                    "speed": None,
                    "usage": {
                        "input_tokens": u.get("inputTokens"),
                        "output_tokens": u.get("outputTokens", None) or None,
                        "cache_read_input_tokens": u.get("cacheReadTokens"),
                        "cache_creation_input_tokens": u.get("cacheWriteTokens"),
                    },
                    "terminal_reason": zc.get("terminal_reason"),
                    "model": zc.get("model"),
                    "result_excerpt": (obj.get("response") or "").strip()[:300] or None,
                }
                continue
            # claude
            dur = obj.get("duration_ms")
            api = obj.get("duration_api_ms")
            # факт-модель и разбивка по моделям — из modelUsage (словарь
            # {имя модели: счётчики}); отвечала одна модель — ключ один,
            # несколько (фолбэк/сабагенты) — факт-модель не выбираем
            mu = obj.get("modelUsage") or {}
            metrics = {
                "session_id": obj.get("session_id"),
                "subtype": obj.get("subtype"),
                "is_error": obj.get("is_error"),
                "num_turns": obj.get("num_turns"),
                "duration_sec": round(dur / 1000, 1) if dur is not None else None,
                "api_sec": round(api / 1000, 1) if api is not None else None,
                "cost_usd": obj.get("total_cost_usd"),
                # ttft_ms — время до первого токенa (финальное событие result);
                # inference_geo / speed — гео и режим инференса из usage
                "ttft_ms": obj.get("ttft_ms"),
                "inference_geo": (obj.get("usage") or {}).get("inference_geo"),
                "speed": (obj.get("usage") or {}).get("speed"),
                "usage": obj.get("usage"),
                "terminal_reason": obj.get("terminal_reason"),
                "model": next(iter(mu)) if len(mu) == 1 else None,
                "result_excerpt": (obj.get("result") or "").strip()[:300] or None,
            }
            if mu:  # разбивка по моделям (форма как у opencode export)
                metrics["tokens_by_model"] = {
                    str(name): {
                        "in": u2.get("inputTokens"),
                        "out": u2.get("outputTokens"),
                        "reasoning": u2.get("thinkingTokens"),
                        "cache_read": u2.get("cacheReadInputTokens"),
                        "cache_write": u2.get("cacheCreationInputTokens"),
                        "cost": u2.get("costUSD"),
                    } for name, u2 in mu.items()
                }
    if not metrics and oc.get("session_id"):
        # opencode: финального result-события нет — metrics собираются из
        # накопителя (длительность — по timestamps первого/последнего события)
        dur = None
        if oc.get("t_first") and oc.get("t_last") and oc["t_last"] >= oc["t_first"]:
            dur = round((oc["t_last"] - oc["t_first"]) / 1000, 1)
        s = oc.get("tok_sum") or {}  # сумма шагов (может быть пустой при сбое CLI)
        metrics = {
            "session_id": oc["session_id"],
            "subtype": None,
            "is_error": oc.get("is_error", False),
            "num_turns": oc.get("num_turns"),
            "duration_sec": dur,
            "api_sec": None,
            "cost_usd": oc.get("cost_usd"),
            # opencode в события json их не отдаёт
            "ttft_ms": None,
            "inference_geo": None,
            "speed": None,
            "usage": {  # сумма шагов; точный итог — из session export
                "input_tokens": s.get("input"),
                "output_tokens": s.get("output"),
                "reasoning_tokens": s.get("reasoning"),
                "cache_read_input_tokens": s.get("cache_read"),
                "cache_creation_input_tokens": s.get("cache_write"),
            },
            "terminal_reason": oc.get("terminal_reason"),
            "model": None,  # факт-модель приходит из session export
            "result_excerpt": (oc.get("result_text") or "")[:300] or None,
        }
    return metrics


# ------------------------------------------------------------------ #
# opencode session export: факт-модель, итоговые токены, тайминги     #
# ------------------------------------------------------------------ #
CLI_EXPORT_TIMEOUT_SEC = 120


def _first_session_id(log_path):
    """Первый sessionID в stream-json логе — родительская сессия прогона
    (события сабагентов несут свой sessionID и не должны его перебить)."""
    try:
        text = Path(log_path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for ln in text.splitlines():
        ln = ln.strip()
        if not ln:
            continue
        try:
            obj = json.loads(ln)
        except ValueError:
            continue
        if isinstance(obj, dict) and obj.get("sessionID"):
            return obj["sessionID"]
    return None


def _export_name_for(log_name):
    """Имя файла session export для лога log_name: основной прогон —
    .hmb-export.json; лог аудита — .hmb-audit-<ts>.export.json (артефакты
    аудита не перезаписывают артефакты основного прогона)."""
    return (CLI_EXPORT_FILE if log_name == CLI_SESSION_FILE
            else f"{Path(log_name).stem}.export.json")


def opencode_export_session(ws, log_name=CLI_SESSION_FILE):
    """`opencode session export <sessionID>` для лога сессии прогона.

    Полный JSON сессии (docs/batch-mode-design.md §2): факт-модель, итоговые
    токены сессии, стоимость, статус завершения (outcome), тайминги
    (busy→idle, firstToken), сообщения с моделью/токенами каждого. JSON
    сохраняется как артефакт workspace (см. _export_name_for) и возвращается;
    None, если export не удался (нет CLI/сессии, ошибка) — не фатально,
    метрики останутся из разбора событий лога.
    """
    exe = shutil.which("opencode")
    if not exe:
        return None
    log_path = ws / log_name
    sid = _first_session_id(log_path)
    if not sid:
        return None
    try:
        r = subprocess.run([exe, "session", "export", sid],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=CLI_EXPORT_TIMEOUT_SEC,
                           stdin=subprocess.DEVNULL)
    except Exception:
        return None
    try:
        export = json.loads(r.stdout or "")
    except ValueError:
        return None
    (ws / _export_name_for(log_name)).write_text(
        json.dumps(export, ensure_ascii=False, indent=2), encoding="utf-8")
    return export


def _enrich_metrics_opencode(metrics, export):
    """Обогащение метрик opencode-прогона из session export
    (docs/batch-mode-design.md §5): факт-модель, итоговые токены сессии
    (разбор событий даёт только шаговые суммы), стоимость, ttft_ms
    (firstToken−created первого ответа), duration (busy→idle), статус
    завершения; tokens_by_model — группировка сообщений по модели (подмена
    модели/сабагенты видны отдельными строками). Значения export
    приоритетны, отсутствующие поля metrics не трогаются. Возвращает metrics.
    """
    info = export.get("info") or {}
    mdl = info.get("model") or {}
    if mdl.get("id"):
        m = f"{mdl.get('providerID', '?')}/{mdl['id']}"
        variant = mdl.get("variant")
        if variant and variant != "default":
            m += f"#{variant}"
        metrics["model"] = m
    tok = info.get("tokens") or {}
    if tok:
        cache = tok.get("cache") or {}
        metrics["usage"] = {
            "input_tokens": tok.get("input"),
            "output_tokens": tok.get("output"),
            "reasoning_tokens": tok.get("reasoning"),
            "cache_read_input_tokens": cache.get("read"),
            "cache_creation_input_tokens": cache.get("write"),
        }
    if info.get("cost") is not None:
        metrics["cost_usd"] = info["cost"]
    outcome = info.get("outcome")
    if outcome:
        if not metrics.get("terminal_reason"):
            metrics["terminal_reason"] = outcome
        if outcome != "succeeded":
            metrics["is_error"] = True
    t = info.get("time") or {}
    if t.get("busy") and t.get("idle") and t["idle"] >= t["busy"]:
        metrics["duration_sec"] = round((t["idle"] - t["busy"]) / 1000, 1)
    by_model = {}
    first_ttft = None
    for msg in export.get("messages") or []:
        if msg.get("type") != "assistant":
            continue
        mt = msg.get("time") or {}
        ft, cr = mt.get("firstToken"), mt.get("created")
        if first_ttft is None and ft and cr and ft >= cr:
            first_ttft = ft - cr
        mm = msg.get("model") or {}
        if not mm.get("id"):
            continue
        key = f"{mm.get('providerID', '?')}/{mm['id']}"
        if mm.get("variant") and mm["variant"] != "default":
            key += f"#{mm['variant']}"
        tk = msg.get("tokens") or {}
        mc = tk.get("cache") or {}
        row = by_model.setdefault(key, {"in": 0, "out": 0, "reasoning": 0,
                                        "cache_read": 0, "cache_write": 0,
                                        "cost": 0.0})
        for k, v in (("in", tk.get("input")), ("out", tk.get("output")),
                     ("reasoning", tk.get("reasoning")),
                     ("cache_read", mc.get("read")),
                     ("cache_write", mc.get("write"))):
            if v:
                row[k] += v
        if msg.get("cost") is not None:
            row["cost"] = round(row["cost"] + msg["cost"], 6)
    if first_ttft is not None:
        metrics["ttft_ms"] = first_ttft
    if by_model:
        metrics["tokens_by_model"] = by_model
    return metrics


def run_cli_agent(cfg, ws, model=None, timeout_min=None, agent="claude",
                  prompt_name="_prompt.txt", log_name=CLI_SESSION_FILE,
                  readonly=False, extra_env=None):
    """Headless-прогон агента внутри workspace (основной прогон и этап audit).

    prompt_name / log_name — имена файла промпта и лога сессии в workspace
    (этап audit использует свои, чтобы не затирать артефакты основного прогона).

    agent: "claude" — `claude -p`, промпт через stdin; "zcode" — `zcode -p
    "<промпт>"`, промпт аргументом, флага --model нет — модель из конфига
    ZCode, фактическая попадает в лог (turn.started → modelSelection);
    "opencode" — `opencode run --format json --thinking`, промпт через stdin,
    --model "provider/model" поддерживается. Права не запрашиваются ни в
    одном варианте — вызывающий код обязан до этого показать WARNING (см.
    run_cli_task). Полный лог пишется в файл log_name (артефакт прогона).

    readonly (этап audit) — режим «только чтение»: у модели отбираются все
    инструменты записи и shell, а всё, что потребовало бы подтверждения,
    отклоняется автоматически:
    - claude — без --dangerously-skip-permissions; `--tools Read,Grep,Glob`
      (остальные built-in инструменты не существуют для модели, включая
      Bash/Write/Edit/Agent — сабагентов породить тоже нельзя) +
      `--permission-mode dontAsk` + `--permission-prompts none` +
      `--strict-mcp-config` (MCP-серверы не загружаются);
    - zcode — `--disallowed-tools` снимает Bash/Write/Edit/Agent/... (mode
      остаётся yolo: подтверждений не будет, но и писать нечем);
    - opencode — без `--auto` (headless сам отклоняет запросы разрешений) +
      deny-правила edit/shell/subagent в конфиге аудита (путь передаётся
      через extra_env → OPENCODE_CONFIG; deny enforced независимо от --auto).
    Финальный текст агента — вердикт; создать файлы он не может, audit.md
    пишет runner (см. audit_task).

    Возвращает (metrics, timed_out, hmb_sec) — hmb_sec это собственный замер
    runner'а (time.monotonic до/после subprocess.run), попадает в метаданные
    workspace и в журнал (колонка hmb_sec).
    """
    if agent == "zcode":
        prompt = (ws / prompt_name).read_text(encoding="utf-8")
        # node + zcode.cjs напрямую: через zcode.CMD многострочный промпт
        # проходит cmd.exe и ломает разбор аргументов (теряются флаги)
        node = shutil.which("node")
        if node and ZCODE_CJS.exists():
            base = [node, str(ZCODE_CJS)]
        else:
            exe = shutil.which("zcode")
            if not exe:
                die("не найдены ни node+ZCODE_CJS, ни zcode в PATH "
                    "(проверь `python -m hmb_runner snapshot`)")
            base = [exe]
        cmdline = base + ["-p", prompt,
                          "--output-format", "stream-json", "--verbose"]
        if readonly:  # audit: пишущих инструментов и shell у аудитора нет
            cmdline += ["--disallowed-tools", *ZCODE_AUDIT_DISALLOWED]
        stdin_src = subprocess.DEVNULL
    elif agent == "opencode":
        exe = shutil.which("opencode")
        if not exe:
            die("CLI не найден: opencode (проверь `python -m hmb_runner snapshot`)")
        cmdline = [exe, "run", "--format", "json"]
        if not readonly:
            cmdline += ["--auto"]  # без него headless отклоняет любые разрешения
        cmdline += ["--thinking"]
        # сессии прогонов не должны замусоривать список сессий opencode:
        # заголовок для опознания + архив (export архивной сессии работает —
        # проверено 2026-12-17)
        cmdline += ["--title", f"hmb {cfg.get('id')}", "--archived"]
        if model:
            cmdline += ["--model", model]
        stdin_src = None  # промпт уходит через stdin (fin ниже)
    else:
        exe = shutil.which("claude")
        if not exe:
            die("CLI не найден: claude (проверь `python -m hmb_runner snapshot`)")
        cmdline = [exe, "-p", "--output-format", "stream-json", "--verbose"]
        if readonly:
            # audit: только чтение — записывающих инструментов и shell у
            # модели нет, всё, что требовало бы подтверждения, отклонено
            cmdline += ["--permission-mode", "dontAsk",
                        "--permission-prompts", "none",
                        "--tools", "Read,Grep,Glob",
                        "--disallowedTools", "mcp__*",
                        "--strict-mcp-config",
                        "--no-session-persistence"]
        else:
            cmdline += ["--dangerously-skip-permissions"]
        if model:
            cmdline += ["--model", model]
        stdin_src = None  # промпт уходит через stdin (fin ниже)
    limit_min = timeout_min or cfg.get("time_limit_min") or 30
    env = os.environ.copy()
    env["DISABLE_AUTOUPDATER"] = "1"  # фиксация версии CLI на время прогона
    if extra_env:
        env.update(extra_env)
    timed_out = False
    stderr_b = b""
    with open(ws / prompt_name, "r", encoding="utf-8") as fin, \
         open(ws / log_name, "w", encoding="utf-8") as flog:
        print(f"агент работает (лимит {limit_min} мин), лог: {ws / log_name}")
        sys.stdout.flush()
        t0 = time.monotonic()
        try:
            r = subprocess.run(cmdline, cwd=str(ws),
                               stdin=stdin_src or fin, stdout=flog,
                               stderr=subprocess.PIPE, timeout=limit_min * 60)
        except subprocess.TimeoutExpired as e:
            r, timed_out, stderr_b = e, True, e.stderr or b""
        else:
            stderr_b = r.stderr or b""
    wall_sec = time.monotonic() - t0
    if timed_out:
        print(f"ТАЙМАУТ: агент не уложился в {limit_min} мин — процесс остановлен, "
              f"лог сессии сохранён, прогон помечен timed_out")
    err = stderr_b.decode("utf-8", errors="replace").strip()
    if err:
        print("stderr CLI (хвост):")
        print("\n".join(err.splitlines()[-10:]))
    metrics = _parse_session(ws / log_name)  # у audit — лог аудита, не основного прогона
    if agent == "opencode":
        # session export: факт-модель, итоговые токены сессии, ttft, duration
        export = opencode_export_session(ws, log_name)
        if export:
            metrics = _enrich_metrics_opencode(metrics, export)
    if metrics.get("duration_sec") is None:  # zcode длительность иногда не отдаёт
        metrics["duration_sec"] = round(wall_sec, 1)
    if timed_out:
        metrics["timed_out"] = True
    return metrics, timed_out, round(wall_sec, 1)


def run_cli_task(task_id, model=None, notes=None, timeout_min=None,
                 force=False, record=True, agent="claude", skip_audit=False,
                 quiet=False):
    """Автоматический прогон: workspace + headless-агент + verifier + журнал.

    quiet (batch mode) — без шапки прогона, WARNING и чекпоинта расхода:
    серия сама печатает компактную строку ячейки (docs/batch-mode-design.md
    §9). Возвращает rec (запись verify), а не passed.
    """
    task_dir, cfg = find_task(task_id)
    ws = workspace_dir(task_id)
    if ws.exists() and not force:
        die(f"workspace уже существует: {ws}\n"
            "  (для пересоздания — `run_cli --force`)")
    _fresh_workspace(ws, task_dir)
    versions = snapshot_versions()
    if agent == "zcode":
        if model:
            die("у headless `zcode -p` нет флага --model: модель (и effort) задаётся "
                f"в самом ZCode (/model, /effort); сейчас там: "
                f"{zcode_default_model() or 'не задана'}")
        # фактическая модель будет взята из лога сессии после прогона;
        # до него заявленная — из конфига ZCode (метаданные/journal:
        # model_requested), как у opencode из его конфига
        model = zcode_default_model()
    elif agent == "opencode":
        if not model:
            model = opencode_default_model()  # фиксируем модель в метаданных прогона
    meta = {"task_id": task_id, "started_utc": now_utc(), "host": host_name(),
            "versions": versions, "model": model, "mode": "cli", "agent": agent}
    (ws / RUN_META_FILE).write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    prompt = (cfg.get("prompt") or "").rstrip() + "\n"
    (ws / "_prompt.txt").write_text(prompt, encoding="utf-8")

    if not quiet:
        print(f"workspace : {ws}")
        print(f"задача    : {task_id} [{cfg.get('category')} / {cfg.get('difficulty')}, "
              f"лимит {cfg.get('time_limit_min')} мин]")
        print(f"агент     : {agent}")
        print(f"версии    : cli {versions['cli']} | python {versions['python']}"
              + (f" | zcode {versions.get('zcode_cli')}" if agent == "zcode" else "")
              + (f" | opencode {versions.get('opencode_cli')}" if agent == "opencode" else "")
              + (f" | модель {model}" if model else ""))
        print("=" * 70)
        if agent == "claude":
            print("WARNING: агент запускается с --dangerously-skip-permissions.")
        elif agent == "zcode":
            print("WARNING: агент zcode работает в режиме yolo (дефолт для -p),")
            print("  подтверждения тоже не запрашиваются.")
        else:  # opencode
            print("WARNING: агент opencode запускается с --auto — разрешения")
            print("  (shell, запись файлов) авто-подтверждаются без вопросов.")
        print("  Подтверждения не запрашиваются: shell-команды, запись и удаление")
        print("  файлов выполняются свободно, ограничение — только таймаут задачи.")
        print("  Рекомендуется изоляция (контейнер/VM); workspace:", ws)
        print("=" * 70)
        print()
        usage_checkpoint()

    metrics, timed_out, hmb_sec = run_cli_agent(cfg, ws, model=model,
                                                timeout_min=timeout_min,
                                                agent=agent)
    # собственный замер runner'а — в метаданные workspace (verify возьмёт оттуда,
    # в т.ч. при отдельном запуске `verify` после прогона)
    meta["hmb_sec"] = hmb_sec
    (ws / RUN_META_FILE).write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    if not quiet:
        print()
        if metrics.get("num_turns") is not None:
            print(f"агент: {metrics['num_turns']} шагов, "
                  f"{metrics.get('duration_sec')} с, "
                  f"terminal_reason={metrics.get('terminal_reason')}")
        print(f"время (замер runner'а): {hmb_sec} с")
    requested_model = model  # заявленная (--model/конфиг) — колонка model_requested
    model = metrics.get("model") or model  # факт (opencode: export; zcode: лог сессии)
    rec = verify_task(task_id, workspace=str(ws), notes=notes, model=model,
                      record=record, metrics=metrics,
                      model_requested=requested_model, quiet=quiet)
    if not skip_audit:
        audit_task(task_dir, cfg, ws, agent=agent, model=model, rec=rec)
    return rec


# ------------------------------------------------------------------ #
# batch mode: серия «задачи × модели» одним запуском                  #
# (docs/batch-mode-design.md §3–§4; харнес ячеек — opencode/claude/   #
# zcode: расход каждой ячейки считается из её же лога сессии, без     #
# usage_checkpoint; у claude cost условный — прайс Opus, у zcode      #
# cost не отдаётся вовсе)                                             #
# ------------------------------------------------------------------ #
BATCH_SPEC_FILE = "batch.yaml"      # нормализованная спецификация в каталоге батча
BATCH_STATE_FILE = "state.jsonl"    # строка на завершённую ячейку (дозапись)
BATCH_CELL_PAUSE_SEC = 1.1          # между ячейками: коллизия имени workspace


def _batch_cells(task_ids, model_list, repeat):
    """Матрица task × model × repeat; обход — round-robin по моделям внутри
    каждой (repeat, задача): дрейф условий машины за серию (фон, троттлинг
    провайдера) бьёт по всем моделям одинаково, а не по одной (§3)."""
    cells = []
    seq = 0
    for rep in range(1, (repeat or 1) + 1):
        for task_id in task_ids:
            for model in model_list:
                seq += 1
                cells.append({"seq": seq, "task_id": task_id,
                              "model": model, "repeat": rep})
    return cells


def _read_jsonl(path):
    """Строки jsonl-файла как список dict'ов (мусор игнорируется)."""
    rows = []
    p = Path(path)
    if not p.exists():
        return rows
    for ln in p.read_text(encoding="utf-8", errors="replace").splitlines():
        ln = ln.strip()
        if not ln:
            continue
        try:
            obj = json.loads(ln)
        except ValueError:
            continue
        if isinstance(obj, dict):
            rows.append(obj)
    return rows


def _batch_state_row(cell, rec=None, error=None):
    """Строка state.jsonl для ячейки: статус, score/checks/verifier_tail
    (материал для отдельного прохода аудита — §8), метрики из session export."""
    rec = rec or {}
    m = rec.get("metrics") or {}
    usage = m.get("usage") or None
    timed = bool(m.get("timed_out"))
    # сбой агента/провайдера: явный error-событие или лог без сессии вообще
    # (CLI упал до первого события)
    errored = (bool(m.get("is_error")) or not m.get("session_id")) and not timed
    return {
        "ts_utc": now_utc(),
        "seq": cell["seq"],
        "repeat": cell["repeat"],
        "task_id": cell["task_id"],
        "model": cell["model"],              # заявленная
        "workspace": rec.get("workspace"),
        "status": "error" if error else ("timed_out" if timed
                                         else ("error" if errored else "ok")),
        "score": rec.get("score"),
        "passed": rec.get("passed"),
        "verifier_suspect": rec.get("verifier_suspect"),
        "checks": rec.get("checks"),
        "verifier_tail": rec.get("verifier_tail"),
        "hmb_sec": rec.get("hmb_sec"),
        "num_turns": m.get("num_turns"),
        "model_actual": rec.get("model"),    # факт (session export)
        "tokens": usage,
        "tokens_by_model": m.get("tokens_by_model"),
        "cost_usd": m.get("cost_usd"),
        "error": str(error) if error else None,
    }


def _append_state(state_path, row):
    with open(state_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def run_batch(spec=None, suite=None, tasks=None, models=None, repeat=None,
              timeout_min=None, notes=None, agent=None, audit=None,
              max_cost_usd=None, record=True, dry_run=False, resume=None):
    """Серия прогонов: матрица «задачи × модели × repeat» на выбранном харнесе
    — opencode | claude | zcode (docs/batch-mode-design.md §3–§4). Ячейка =
    обычный run_cli_task в тихом режиме (без чекпоинта расхода и шапки
    прогона: токены/стоимость/факт-модель берутся из лога сессии самого
    агента, §5). У zcode матрица вырождается в задачи × [модель из конфига
    ZCode] × repeat (--models запрещён: у headless `zcode -p` флага --model
    нет). Каждая завершённая ячейка дописывается в <каталог
    батча>/state.jsonl, так что `--resume <каталог>` докручивает недостающее
    (крах процесса и Ctrl+C безопасны). Ошибка одной ячейки серию
    не останавливает. Спецификация — флаги или --spec/--suite yaml
    (CLI-флаги приоритетнее полей файла).

    Возвращает код выхода: 0 — все ячейки завершились (FAIL по score — тоже
    завершённое измерение), 1 — есть ошибки ячеек, 2 — остановлено по бюджету
    (--max-cost-usd), 130 — прервано оператором (продолжение — --resume).
    """
    if resume:
        bdir = Path(resume).resolve()
        if not (bdir / BATCH_SPEC_FILE).exists():
            die(f"в каталоге батча нет {BATCH_SPEC_FILE}: {bdir / BATCH_SPEC_FILE}")
        data = load_yaml(bdir / BATCH_SPEC_FILE) or {}
        cells = [c for c in (data.get("cells") or []) if isinstance(c, dict)]
        if not cells:
            die(f"в {bdir / BATCH_SPEC_FILE} нет ячеек")
        agent = agent or data.get("agent") or "opencode"
        models = list(data.get("models") or [])
        tasks = list(data.get("tasks") or [])
        repeat = int(data.get("repeat") or 1)
        if timeout_min is None:
            timeout_min = data.get("timeout_min")
        if audit is None:
            audit = bool(data.get("audit"))
        if max_cost_usd is None:
            max_cost_usd = data.get("max_cost_usd") or 0
        if notes is None:
            notes = data.get("notes")
        done = {r["seq"] for r in _read_jsonl(bdir / BATCH_STATE_FILE)
                if r.get("seq") is not None}
        print(f"resume батча {bdir.name}: готово {len(done)}/{len(cells)}, "
              f"осталось {len(cells) - len(done)}")
        print()
    else:
        data = {}
        if spec:
            spath = Path(spec)
            if not spath.exists():
                spath = ROOT / "suites" / f"{spec}.yaml"
            if not spath.exists():
                die(f"spec не найден: {spec} (и {spath})")
            data = load_yaml(spath) or {}
            if data.get("suite") and not (tasks or data.get("tasks")):
                suite = data["suite"]  # spec ссылается на набор задач
        if suite:
            fpath = Path(suite)
            if not fpath.exists():
                fpath = ROOT / "suites" / f"{suite}.yaml"
            if not fpath.exists():
                die(f"suite не найден: {suite} (и {fpath})")
            sdata = load_yaml(fpath) or {}
            tasks = tasks or sdata.get("tasks") or []
        task_ids = list(tasks or data.get("tasks") or [])
        models = list(models or data.get("models") or [])
        agent = agent or data.get("agent") or "opencode"
        repeat = repeat or data.get("repeat") or 1
        if timeout_min is None:
            timeout_min = data.get("timeout_min")
        if audit is None:
            audit = bool(data.get("audit"))
        if max_cost_usd is None:
            max_cost_usd = data.get("max_cost_usd") or 0
        if notes is None:
            notes = data.get("notes")
        if agent not in ("claude", "zcode", "opencode"):
            die(f"неизвестный агент батча: {agent!r} (claude|zcode|opencode)")
        if agent == "zcode":
            # у headless `zcode -p` флага --model нет, модель (и effort)
            # фиксируется в конфиге ZCode — multi-model матрица в одной
            # серии на zcode невозможна (сравнение моделей — отдельные
            # батчи с переключением конфига между ними, README §4.3)
            if models:
                die("для --agent zcode --models/models: не поддерживаются: у headless "
                    "`zcode -p` нет флага --model — модель (и effort) фиксируется "
                    f"в конфиге ZCode (сейчас: {zcode_default_model() or 'не задана'}); "
                    "сравнение моделей на zcode — отдельные батчи с переключением "
                    "конфига (/model) между ними")
            zmodel = zcode_default_model()
            if not zmodel:
                die(f"в конфиге ZCode не задана модель по умолчанию "
                    f"({ZCODE_PROVIDER_CONFIG}, defaultModelSelection): задай её "
                    "в ZCode (/model) — иначе headless-прогонам не на чем работать "
                    "(и нечем измерять факт-модель)")
            models = [zmodel]  # матрица = задачи × [модель из конфига] × repeat
        if not models:
            die("укажи модели: --models <...> (или models: в spec; для zcode "
                "не задаются — модель берётся из конфига ZCode)")
        if not task_ids:
            die("укажи задачи: --tasks <id ...> / --suite <имя> / --spec <файл> "
                "(или tasks: в spec)")
        for t in task_ids:  # fail fast: несуществующий id ронял бы ячейку
            find_task(t)
        if agent == "opencode":
            for mdl in models:
                if "/" not in str(mdl):
                    die(f"модель без провайдера: {mdl} (формат provider/model)")
            if not shutil.which("opencode"):
                die("CLI не найден: opencode (проверь `python -m hmb_runner snapshot`)")
        elif agent == "zcode":
            # Windows: node+ZCODE_CJS напрямую (zcode.CMD ломает многострочный
            # промпт через cmd.exe), иначе zcode из PATH — на Ubuntu сработает
            # существующий fallback shutil.which("zcode")
            if not ((shutil.which("node") and ZCODE_CJS.exists())
                    or shutil.which("zcode")):
                die("не найдены ни node+ZCODE_CJS, ни zcode в PATH "
                    "(проверь `python -m hmb_runner snapshot`)")
        else:  # claude
            if not shutil.which("claude"):
                die("CLI не найден: claude (проверь `python -m hmb_runner snapshot`)")
        cells = _batch_cells(task_ids, models, repeat)
        if dry_run:
            print(f"batch (dry-run): {len(cells)} прогонов "
                  f"({len(task_ids)} задач × {len(models)} моделей × {repeat} повтора), "
                  f"агент {agent}"
                  + (f", бюджет ${max_cost_usd:g}" if max_cost_usd else "")
                  + (f", аудит ячеек" if audit else ""))
            if agent == "zcode":
                print(f"  модель zcode: {models[0]} — из конфига ZCode "
                      "(у headless `zcode -p` флага --model нет; смена моделей — "
                      "отдельные батчи с /model между ними)")
            for c in cells:
                print(f"  {c['seq']:3}. {c['task_id']} × {c['model']} (rep {c['repeat']})")
            return 0
        bdir = RESULTS_DIR / f"batch-{datetime.now().strftime(WS_TS_FORMAT)}"
        if bdir.exists():
            die(f"каталог батча уже существует: {bdir}\n  (два запуска в одну секунду?)")
        bdir.mkdir(parents=True)
        batch_spec = {
            "name": bdir.name, "created_utc": now_utc(), "host": host_name(),
            "agent": agent, "tasks": task_ids, "models": models,
            "repeat": repeat, "timeout_min": timeout_min, "audit": bool(audit),
            "max_cost_usd": max_cost_usd, "notes": notes,
            "versions": snapshot_versions(), "cells": cells,
        }
        try:
            import yaml
            (bdir / BATCH_SPEC_FILE).write_text(
                yaml.safe_dump(batch_spec, allow_unicode=True, sort_keys=False),
                encoding="utf-8")
        except ImportError:
            die("нужен PyYAML: pip install pyyaml")
        done = set()
        print(f"batch: {len(cells)} прогонов ({len(task_ids)} задач × "
              f"{len(models)} моделей × {repeat} повтора), агент {agent}")
        print(f"каталог : {bdir}")
        print(f"журнал  : {'пишется' if record else 'не пишется (--no-record)'}"
              + (", аудит ячеек: включён (--audit)" if audit
                 else ", аудит ячеек: выключен")
              + (f", бюджет: ${max_cost_usd:g}" if max_cost_usd
                 else ", бюджет: без лимита"))
        if agent == "claude":
            print("WARNING: каждая ячейка — headless-прогон claude с "
                  "--dangerously-skip-permissions:")
        elif agent == "zcode":
            print("WARNING: каждая ячейка — headless-прогон zcode в режиме yolo:")
        else:  # opencode
            print("WARNING: каждая ячейка — headless-прогон opencode с --auto:")
        print("  разрешения (shell, запись файлов) авто-подтверждаются без")
        print("  вопросов. Рекомендуется изоляция (контейнер/VM).")
        print("=" * 70)
        print()

    state_path = bdir / BATCH_STATE_FILE
    t0 = time.monotonic()
    spent = 0.0
    n_err = n_timed = 0
    first_action = True
    try:
        for i, cell in enumerate(cells, 1):
            if cell["seq"] in done:
                print(f"[{i}/{len(cells)}] seq {cell['seq']} — готово ранее, пропуск")
                continue
            if max_cost_usd and spent >= max_cost_usd:
                print()
                print(f"СТОП по бюджету: накоплено ${spent:.2f} >= ${max_cost_usd:g} — "
                      f"не выполнено ячеек: {1 + len(cells) - i}")
                print(f"продолжение серии: python -m hmb_runner run_batch "
                      f"--resume \"{bdir}\"")
                return 2
            if not first_action:
                time.sleep(BATCH_CELL_PAUSE_SEC)  # коллизия имени workspace
            first_action = False
            print(f"[{i}/{len(cells)}] {cell['task_id']} × {cell['model']} "
                  f"(rep {cell['repeat']})")
            sys.stdout.flush()
            cell_notes = f"batch:{bdir.name} rep{cell['repeat']}"
            if notes:
                cell_notes += f" | {notes}"
            try:
                # zcode флаг --model не принимает: в state заявленная —
                # cell["model"] (конфиг на момент старта серии), а run_cli_task
                # сам ставит модель из конфига ZCode в метаданные/model_requested
                rec = run_cli_task(cell["task_id"],
                                   model=None if agent == "zcode" else cell["model"],
                                   notes=cell_notes, timeout_min=timeout_min,
                                   force=True, record=record, agent=agent,
                                   skip_audit=not audit, quiet=True)
            except (SystemExit, Exception) as e:  # die()/сбой ячейки серию не роняют
                n_err += 1
                print(f"    ОШИБКА: {e}")
                _append_state(state_path,
                              _batch_state_row(cell, error=e))
                continue
            m = rec.get("metrics") or {}
            usage = m.get("usage") or {}
            cost = m.get("cost_usd")
            if isinstance(cost, (int, float)):
                spent += cost
            timed = bool(m.get("timed_out"))
            errored = (bool(m.get("is_error")) or not m.get("session_id")) and not timed
            if timed:
                n_timed += 1
            if errored:
                n_err += 1
            tok_in = usage.get("input_tokens")
            tok_out = usage.get("output_tokens")
            # токены/стоимость у агентов опциональны (zcode cost не отдаёт,
            # токены может не отдать) — без данных печатаем прочерк, агрегаты
            # (§6–§7) тоже переносят отсутствие прочерком
            tok_txt = "—" if tok_in is None and tok_out is None \
                else f"{((tok_in or 0) + (tok_out or 0)) / 1000:.1f}k tok"
            fail_names = [name for ok, name, _ in (rec.get("checks") or []) if not ok]
            line = (f"    {'PASS' if rec.get('passed') else 'FAIL'} "
                    f"score={rec.get('score')} | {rec.get('hmb_sec')} с | "
                    f"{tok_txt} | "
                    + (f"${cost:g}" if isinstance(cost, (int, float)) else "$—"))
            if fail_names:
                line += " | FAIL: " + ", ".join(fail_names[:3]) \
                        + ("…" if len(fail_names) > 3 else "")
            if errored:
                line += " | ОШИБКА АГЕНТА"
            if rec.get("verifier_suspect"):
                line += " | verifier_suspect!"
            print(line)
            _append_state(state_path, _batch_state_row(cell, rec=rec))
    except KeyboardInterrupt:
        print()
        print(f"прервано оператором. Продолжение серии: "
              f"python -m hmb_runner run_batch --resume \"{bdir}\"")
        return 130
    elapsed = time.monotonic() - t0
    n_done = sum(1 for c in cells if c["seq"] not in done) - n_err - n_timed
    print()
    print("=" * 70)
    print(f"итог: ok {n_done}, timed_out {n_timed}, error {n_err}"
          + (f", ранее готово {len(done)}" if done else "")
          + f" | ${spent:g} | {int(elapsed) // 60} мин {int(elapsed) % 60} с")
    print(f"state: {state_path}")
    _print_score_matrix(tasks or data.get("tasks") or [], models, state_path)
    summary = write_batch_summary(bdir)
    if summary:
        print(f"сводка: {summary}")
    return 1 if n_err else 0


# ------------------------------------------------------------------ #
# batch mode, шаг 3: сводка task × model (summary.jsonl + summary.xlsx) #
# ------------------------------------------------------------------ #
def _median(vals):
    vals = sorted(v for v in vals if v is not None)
    if not vals:
        return None
    n = len(vals)
    mid = n // 2
    return vals[mid] if n % 2 else (vals[mid - 1] + vals[mid]) / 2


def _aggregate_batch(rows):
    """Группировка строк state.jsonl по (task_id, model) → агрегаты ячейки
    матрицы: медианы score/времени/шагов, pass@1, суммы токенов и стоимости,
    счётчики статусов. Ячейки без завершённых прогонов — None-агрегаты.
    Токены/стоимость у zcode/claude опциональны: если ни в одной ячейке
    группы этих данных нет, суммы = None — в сводках печатается прочерк,
    а не 0 (ноль выглядел бы как «прогон бесплатный», что неверно)."""
    groups = {}
    for r in rows:
        key = (r.get("task_id"), r.get("model"))
        groups.setdefault(key, []).append(r)
    agg = {}
    for key, grp in groups.items():
        scored = [r for r in grp if r.get("score") is not None
                  and r.get("status") != "error"]
        usage_rows = [r.get("tokens") or {} for r in grp]
        tok_in = [u["input_tokens"] for u in usage_rows
                  if u.get("input_tokens") is not None]
        tok_out = [u["output_tokens"] for u in usage_rows
                   if u.get("output_tokens") is not None]
        costs = [r["cost_usd"] for r in grp if r.get("cost_usd") is not None]
        agg[key] = {
            "runs": len(grp),
            "ok": sum(1 for r in grp if r.get("status") == "ok"),
            "timed_out": sum(1 for r in grp if r.get("status") == "timed_out"),
            "error": sum(1 for r in grp if r.get("status") == "error"),
            "score_median": _median([r.get("score") for r in scored]),
            "pass_rate": (sum(1 for r in scored if r.get("passed")) / len(scored)
                          if scored else None),
            "hmb_sec_median": _median([r.get("hmb_sec") for r in grp]),
            "num_turns_median": _median([r.get("num_turns") for r in grp]),
            "tokens_in_sum": sum(tok_in) if tok_in else None,
            "tokens_out_sum": sum(tok_out) if tok_out else None,
            "cost_sum": sum(costs) if costs else None,
        }
    return agg


def _print_score_matrix(task_ids, models, state_path):
    """Консольная матрица score (медиана по ячейкам) после серии."""
    rows = _read_jsonl(state_path)
    agg = _aggregate_batch(rows)
    if not agg or not models:
        return
    w = max([len(str(m)) for m in models] + [8]) + 2
    print("матрица score (медиана; «—» — нет завершённых прогонов):")
    print("  " + f"{'задача':30}" + "".join(f"{str(m):>{w}}" for m in models))
    for t in task_ids:
        cells_txt = ""
        for m in models:
            a = agg.get((t, m))
            score = a.get("score_median") if a else None
            mark = "!" if a and (a.get("error") or a.get("timed_out")) else ""
            cells_txt += f"{('—' if score is None else f'{score:.2f}{mark}'):>{w}}"
        print("  " + f"{str(t):30}" + cells_txt)
    print()


def write_batch_summary(bdir):
    """Сводка батча (docs/batch-mode-design.md §6–§7): summary.jsonl
    (агрегаты task × model) и summary.xlsx:
    - лист «Матрица» — блоки метрик (строки) × модели (колонки): score
      (медиана + счёт PASS), pass@1 (при repeat > 1), медианы времени/шагов,
      суммы токенов и стоимости, счётчики статусов; прочерк «—» — нет данных;
    - лист «Прогоны» — long-format: строка на ячейку state.jsonl;
    - лист «Ошибки» — ячейки timed_out/error с причиной;
    - лист «Аудит» — вердикты из audit.jsonl (если аудит уже проводился).
    Перезаписывается при каждом вызове (run_batch / audit_batch / resume) —
    это регенерация, история в state.jsonl/audit.jsonl не трогается.
    Возвращает путь xlsx или None (нет openpyxl).
    """
    bdir = Path(bdir)
    rows = _read_jsonl(bdir / BATCH_STATE_FILE)
    spec = load_yaml(bdir / BATCH_SPEC_FILE) or {}
    task_ids = list(spec.get("tasks") or [])
    models = list(spec.get("models") or [])
    repeat = int(spec.get("repeat") or 1)
    for r in rows:  # ячейки вне spec (на всякий случай) — в хвост матриц
        if r.get("task_id") not in task_ids:
            task_ids.append(r["task_id"])
        if r.get("model") not in models:
            models.append(r["model"])
    agg = _aggregate_batch(rows)

    agg_rows = []
    for t in task_ids:
        for m in models:
            a = agg.get((t, m))
            if not a:
                continue
            agg_rows.append(dict(a, task_id=t, model=m))
    summary_path = bdir / "summary.jsonl"
    with open(summary_path, "w", encoding="utf-8") as f:
        for a in agg_rows:
            f.write(json.dumps(a, ensure_ascii=False) + "\n")

    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font
    except ImportError:
        print("внимание: openpyxl не установлен — summary.xlsx не создан "
              "(pip install openpyxl)")
        return None

    wb = Workbook()
    ws = wb.active
    ws.title = "Матрица"
    header_rows = []

    def block(label, fmt):
        """Блок метрики: заголовок (модели в колонках) + строка на задачу."""
        ws.append((label, *[str(m) for m in models]))
        header_rows.append(ws.max_row)
        for t in task_ids:
            ws.append((str(t), *[fmt(agg.get((t, m))) for m in models]))
        ws.append(())

    block("score (медиана)",
          lambda a: "—" if not a or a.get("score_median") is None
          else f"{a['score_median']:.2f}")
    if repeat > 1:
        block("pass@1",
              lambda a: "—" if not a or a.get("pass_rate") is None
              else f"{a['pass_rate']:.2f}")
    block("медиана времени, с",
          lambda a: "—" if not a or a.get("hmb_sec_median") is None
          else round(float(a["hmb_sec_median"]), 1))
    block("медиана шагов",
          lambda a: "—" if not a or a.get("num_turns_median") is None
          else round(float(a["num_turns_median"]), 0))
    block("токены in+out, k",
          lambda a: "—" if not a or (a["tokens_in_sum"] is None
                                     and a["tokens_out_sum"] is None)
          else round(((a["tokens_in_sum"] or 0) + (a["tokens_out_sum"] or 0)) / 1000, 1))
    block("стоимость, $",
          lambda a: "—" if not a or a["cost_sum"] is None
          else round(float(a["cost_sum"]), 4))
    block("прогонов ok/timed/error",
          lambda a: "—" if not a else f"{a['ok']}/{a['timed_out']}/{a['error']}")
    for r in header_rows:
        for cell in ws[r]:
            cell.font = Font(bold=True)
    ws.column_dimensions["A"].width = 26
    for i in range(len(models)):
        ws.column_dimensions[ws.cell(row=1, column=i + 2).column_letter].width = \
            min(40, max(12, len(str(models[i])) + 2))

    ws2 = wb.create_sheet("Прогоны")
    hdr = ["seq", "rep", "task", "model", "status", "score", "passed", "hmb_sec",
           "steps", "tok_in", "tok_out", "tok_reasoning", "tok_cache_read",
           "tok_cache_write", "cost_usd", "model_actual", "workspace", "error"]
    ws2.append(hdr)
    for r in rows:
        u = r.get("tokens") or {}
        ws2.append([
            r.get("seq"), r.get("repeat"), r.get("task_id"), r.get("model"),
            r.get("status"), r.get("score"), r.get("passed"), r.get("hmb_sec"),
            r.get("num_turns"),
            u.get("input_tokens"), u.get("output_tokens"),
            u.get("reasoning_tokens"), u.get("cache_read_input_tokens"),
            u.get("cache_creation_input_tokens"),
            r.get("cost_usd"), r.get("model_actual"),
            r.get("workspace"), r.get("error"),
        ])
    for cell in ws2[1]:
        cell.font = Font(bold=True)
    for col, width in (("A", 6), ("B", 6), ("C", 26), ("D", 34), ("E", 10),
                       ("F", 8), ("G", 8), ("H", 9), ("I", 8), ("T", 20),
                       ("R", 60)):
        ws2.column_dimensions[col].width = width

    ws3 = wb.create_sheet("Ошибки")
    ws3.append(("seq", "task", "model", "status", "причина"))
    broken = [r for r in rows if r.get("status") in ("error", "timed_out")
              or r.get("verifier_suspect")]
    if broken:
        for r in broken:
            ws3.append((r.get("seq"), r.get("task_id"), r.get("model"),
                        r.get("status"),
                        r.get("error") or ("timed_out" if r.get("status") == "timed_out"
                                           else "verifier_suspect")))
    else:
        ws3.append(("нет", "", "", "", ""))
    for cell in ws3[1]:
        cell.font = Font(bold=True)
    ws3.column_dimensions["E"].width = 80

    audit_rows = _read_jsonl(bdir / "audit.jsonl")
    if audit_rows:
        ws4 = wb.create_sheet("Аудит")
        ws4.append(("ts_utc", "task", "model (прогон)", "аудитор", "модель аудитора",
                    "вердикт", "cost_usd", "workspace"))
        for r in audit_rows:
            ws4.append((r.get("ts_utc"), r.get("task_id"), r.get("model_run"),
                        r.get("agent_audit"), r.get("model_audit"),
                        r.get("verdict"), r.get("cost_usd"), r.get("workspace")))
        for cell in ws4[1]:
            cell.font = Font(bold=True)
        ws4.column_dimensions["G"].width = 12
        ws4.column_dimensions["H"].width = 60

    path = bdir / "summary.xlsx"
    wb.save(path)
    return path


# ------------------------------------------------------------------ #
# batch mode, шаг 4: audit_batch — отдельный проход аудита по батчу    #
# (docs/batch-mode-design.md §8: харнес и модель аудитора задаёт       #
# оператор; расход аудитора учитывается отдельно от измеряемых ячеек)  #
# ------------------------------------------------------------------ #
AUDIT_STATE_FILE = "audit.jsonl"    # в каталоге батча: строка на аудит ячейки


def _parse_verdict(audit_md_path):
    """Вердикт из audit.md: «несправедливо» проверяется раньше «справедливо» —
    это подстрока (§8). Вернёт справедливо|несправедливо|unknown."""
    try:
        text = Path(audit_md_path).read_text(encoding="utf-8",
                                             errors="replace").lower()
    except OSError:
        return "unknown"
    if "несправедливо" in text:
        return "несправедливо"
    if "справедливо" in text:
        return "справедливо"
    return "unknown"


def audit_batch(batch_dir, agent=None, model=None, only_fail=False, limit=None,
                fresh=False, include_broken=False, timeout_min=None):
    """Отдельный проход аудита по завершённому батчу (§8): перепроверка
    вердиктов verifier'а выбранным оператором харнесом/моделью (могут
    отличаться от измеряемых). Ячейки: status ok (FAIL-сначала при
    --only-fail); timed_out/error — с --include-broken; уже аудированные
    (в workspace есть <ts>_audit/) пропускаются, --fresh — повторить.
    Результаты — audit.jsonl в каталоге батча (расход аудитора отдельно от
    измеряемых ячеек!) + лист «Аудит» в пересобранной summary.xlsx.
    usage_checkpoint — один на проход и только для не-opencode аудитора
    (у opencode расход автоматический из session export).
    Возвращает код выхода: 0 — аудиты выполнены, 1 — есть ошибки аудита.
    """
    bdir = Path(batch_dir).resolve()
    if not (bdir / BATCH_SPEC_FILE).exists():
        die(f"в каталоге батча нет {BATCH_SPEC_FILE}: {bdir / BATCH_SPEC_FILE}")
    state_rows = _read_jsonl(bdir / BATCH_STATE_FILE)
    if not state_rows:
        die(f"в батче нет завершённых ячеек ({bdir / BATCH_STATE_FILE})")
    agent = agent or "opencode"
    if agent == "zcode" and model:
        die("у headless `zcode -p` нет флага --model: модель (и effort) задаётся "
            f"в самом ZCode (/model, /effort); сейчас там: "
            f"{zcode_default_model() or 'не задана'}")
    if agent == "opencode" and not model:
        model = opencode_default_model()

    selected = [r for r in state_rows
                if r.get("status") == "ok"
                or (include_broken and r.get("status") in ("timed_out", "error"))]
    if only_fail:
        selected = [r for r in selected if r.get("passed") is False]
    if limit:
        selected = selected[:limit]
    todo, skipped_audited, skipped_ws = [], 0, 0
    for r in selected:
        wsp = r.get("workspace")
        if not wsp or not Path(wsp).exists():
            skipped_ws += 1
            continue
        if not fresh and any(Path(wsp).glob(f"*{AUDIT_DIRNAME}")):
            skipped_audited += 1
            continue
        todo.append(r)
    if not todo:
        print(f"аудировать нечего: ячеек выбрано {len(selected)}, "
              f"уже аудировано {skipped_audited}, workspace отсутствует {skipped_ws}")
        return 0
    print(f"audit_batch: {len(todo)} аудитов агентом {agent}"
          + (f" модель {model}" if model else "") + f", батч {bdir.name}")
    if skipped_audited or skipped_ws:
        print(f"  пропущены: уже аудировано {skipped_audited}, "
              f"workspace отсутствует {skipped_ws} (--fresh — повторить)")
    print("=" * 70)
    print()
    if agent != "opencode":  # расход аудитора виден только на дашборде
        usage_checkpoint()
    audit_path = bdir / AUDIT_STATE_FILE
    n_err = 0
    for i, r in enumerate(todo, 1):
        wsp = Path(r["workspace"])
        print(f"[{i}/{len(todo)}] {r.get('task_id')} × {r.get('model')} "
              f"(score {r.get('score')}) — аудитор {agent}"
              + (f"/{model}" if model else ""))
        sys.stdout.flush()
        rec = {k: r.get(k) for k in ("task_id", "score", "passed",
                                     "verifier_suspect", "checks", "verifier_tail")}
        try:
            task_dir, cfg = find_task(r["task_id"])
            res = audit_task(task_dir, cfg, wsp, agent=agent, model=model,
                             rec=rec, timeout_min=timeout_min, checkpoint=False)
        except (SystemExit, Exception) as e:
            n_err += 1
            print(f"    ОШИБКА АУДИТА: {e}")
            _append_state(audit_path, {
                "ts_utc": now_utc(), "workspace": str(wsp),
                "task_id": r.get("task_id"), "model_run": r.get("model"),
                "status_run": r.get("status"), "agent_audit": agent,
                "model_audit": model, "verdict": "unknown",
                "error": str(e),
            })
            continue
        m = (res or {}).get("metrics") or {}
        verdict = _parse_verdict(Path(res["audit_dir"]) / "audit.md")
        print(f"    вердикт: {verdict} | {m.get('duration_sec')} с | "
              f"{(m.get('usage') or {}).get('input_tokens')} in / "
              f"{(m.get('usage') or {}).get('output_tokens')} out tok | "
              f"${(m.get('cost_usd') or 0):g}")
        _append_state(audit_path, {
            "ts_utc": now_utc(), "workspace": str(wsp),
            "task_id": r.get("task_id"), "model_run": r.get("model"),
            "status_run": r.get("status"), "agent_audit": agent,
            "model_audit": model, "verdict": verdict,
            "audit_dir": res.get("audit_dir"),
            "audit_log": res.get("audit_log"),
            "tokens": m.get("usage"), "cost_usd": m.get("cost_usd"),
            "hmb_sec": res.get("hmb_sec"), "timed_out": res.get("timed_out"),
        })
    print()
    print("=" * 70)
    done_rows = [r for r in _read_jsonl(audit_path) if r.get("verdict")]
    counts = {v: sum(1 for r in done_rows if r.get("verdict") == v)
              for v in ("справедливо", "несправедливо", "unknown")}
    print(f"итог прохода: справедливо {counts['справедливо']}, "
          f"несправедливо {counts['несправедливо']}, unknown {counts['unknown']}"
          + (f", ошибок аудита {n_err}" if n_err else ""))
    unfair = [r for r in done_rows if r.get("verdict") == "несправедливо"]
    for r in unfair:
        adir = r.get("audit_dir") or ""
        print(f"  НЕСПРАВЕДЛИВО: {r.get('task_id')} × {r.get('model_run')} "
              f"→ {Path(adir) / 'audit.md' if adir else '(audit.md не найден)'}")
    if unfair:
        print("  по итогам: доработай verifier и перезапусти "
              "`python -m hmb_runner verify <task-id> --workspace <dir>` — "
              "исправленная оценка допишется в журнал отдельной строкой")
    summary = write_batch_summary(bdir)  # пересборка: + лист «Аудит»
    if summary:
        print(f"сводка (с аудитом): {summary}")
    return 1 if n_err else 0


CHECK_RE = re.compile(r"^(ok|FAIL)\s+(\S+)(?:\s+\((.*)\))?\s*$", re.M)


def _read_details(ws):
    """Читает детальные кейсы, дописанные verifier'ом в $HMB_DETAILS (jsonl).

    Возвращает список dict'ов (по одному на строку); мусорные строки игнорируются.
    """
    path = ws / ".hmb-details.jsonl"
    details = []
    if path.exists():
        for ln in path.read_text(encoding="utf-8").splitlines():
            ln = ln.strip()
            if not ln:
                continue
            try:
                obj = json.loads(ln)
            except ValueError:
                continue
            if isinstance(obj, dict):
                details.append(obj)
        path.unlink()
    return details


def run_verifier(task_dir, cfg, ws, timeout_sec=180):
    """Запускает verifier задачи.

    Возвращает (score, passed, хвост вывода, verifier_suspect, checks, details),
    checks — список (ok, имя_проверки, пояснение) из строк "ok/FAIL <имя> (<пояснение>)",
    details — детальные кейсы из $HMB_DETAILS (см. _read_details).
    Контракт verifier'а: печатает строку "SCORE: <доля 0..1>", код выхода 0,
    если verifier сам отработал (даже при score=0); ненулевой код — verifier сломан.
    """
    vcfg = cfg.get("verify") or {}
    cmd = str(vcfg.get("cmd") or "")
    if not cmd:
        die(f"в {task_dir / 'task.yaml'} не задан verify.cmd")
    if cmd.startswith("python"):
        cmd = f'"{sys.executable}"' + cmd[len("python"):]
    details_path = ws / ".hmb-details.jsonl"
    if details_path.exists():  # хвост прошлого прогона (например, после таймаута)
        details_path.unlink()
    env = os.environ.copy()
    env["HMB_WORKSPACE"] = str(ws)
    env["HMB_DETAILS"] = str(ws / ".hmb-details.jsonl")
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    try:
        r = subprocess.run(cmd, shell=True, cwd=str(task_dir), env=env,
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout_sec,
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return 0.0, False, "verifier: таймаут", True, [], []
    out = r.stdout or ""
    if (r.stderr or "").strip():
        out += "\n[stderr]\n" + r.stderr.strip()
    tail = "\n".join(out.strip().splitlines()[-40:])
    checks = [(m.group(1) == "ok", m.group(2), m.group(3) or "")
              for m in CHECK_RE.finditer(out)]
    details = _read_details(ws)
    score = None
    for m in re.finditer(r"^SCORE:\s*([0-9]*\.?[0-9]+)\s*$", out, re.M):
        score = float(m.group(1))
    if r.returncode != 0:
        return 0.0, False, tail + "\n(verifier завершился с ошибкой — проверь verify.cmd)", True, checks, details
    if score is None:
        return 0.0, False, tail + "\n(verifier не напечатал SCORE:)", True, checks, details
    score = max(0.0, min(1.0, score))
    return score, score >= 1.0, tail, False, checks, details


def write_excel_report(rec, checks, details):
    """Отчёт прогона: results/report-<таймстемп>-<task-id>.xlsx.

    Лист «Статистика» — общие данные запуска, лист «Ошибки» — проваленные
    проверки (или причина сбоя verifier'а), лист «Кейсы» — детальные кейсы
    из $HMB_DETAILS (исходные данные, ответ системы, эталон).
    Возвращает путь или None (нет openpyxl).
    """
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font
    except ImportError:
        print("внимание: openpyxl не установлен — excel-отчёт не сформирован "
              "(pip install openpyxl)")
        return None
    RESULTS_DIR.mkdir(exist_ok=True)
    path = RESULTS_DIR / (f"report-{datetime.now().strftime(WS_TS_FORMAT)}"
                          f"-{rec['task_id']}.xlsx")

    versions = rec.get("versions") or {}
    dur = rec.get("hmb_sec")
    wb = Workbook()
    ws = wb.active
    ws.title = "Статистика"
    rows = [
        ("дата/время (utc)", rec.get("ts_utc")),
        ("задача", rec.get("task_id")),
        ("категория", rec.get("category")),
        ("scoring", rec.get("scoring")),
        ("score", rec.get("score")),
        ("итог", "PASS" if rec.get("passed") else "FAIL"),
        ("проверок", f"{len(checks)} всего, "
                     f"{sum(1 for ok, _, _ in checks if ok)} ok, "
                     f"{sum(1 for ok, _, _ in checks if not ok)} FAIL"),
        ("verifier корректен", "нет" if rec.get("verifier_suspect") else "да"),
        ("время" + ("" if rec.get("mode") == "cli" else " от start"),
         None if dur is None else f"{dur // 60} мин {dur % 60} с ({dur} с)"),
        ("модель", rec.get("model") or versions.get("model") or "не указана"),
        ("расширение", versions.get("extension")),
        ("vscode", versions.get("vscode")),
        ("cli", versions.get("cli")),
        ("python", versions.get("python")),
        ("хост", rec.get("host")),
        ("workspace", rec.get("workspace")),
        ("заметки", rec.get("notes")),
    ]
    m = rec.get("metrics")
    if m:
        usage = m.get("usage") or {}
        rows += [
            ("шагов агента", m.get("num_turns")),
            ("время агента / api (с)", None if m.get("duration_sec") is None
             else f"{m.get('duration_sec')} / {m.get('api_sec')}"),
            ("токены in/out (кэш read/creation)",
             f"{usage.get('input_tokens', 0)} / {usage.get('output_tokens', 0)} "
             f"({usage.get('cache_read_input_tokens', 0)} / "
             f"{usage.get('cache_creation_input_tokens', 0)})"),
                        ("стоимость (usd)", m.get("cost_usd")),
            ("ttft_ms / inference_geo / speed",
             "%s / %s / %s" % (m.get("ttft_ms"), m.get("inference_geo"),
                               m.get("speed"))),
            ("terminal_reason", m.get("terminal_reason")),
            ("timed_out", bool(m.get("timed_out"))),
            ("session_id", m.get("session_id")),
        ]
    ws.append(("параметр", "значение"))
    for row in rows:
        ws.append(row)
    ws["A1"].font = Font(bold=True)
    ws["B1"].font = Font(bold=True)
    ws.column_dimensions["A"].width = 18
    ws.column_dimensions["B"].width = 100

    ws2 = wb.create_sheet("Ошибки")
    ws2.append(("проверка", "описание"))
    errors = [(name, hint) for ok, name, hint in checks if not ok]
    if rec.get("verifier_suspect"):
        errors.append(("verifier", rec.get("verifier_tail")
                       or "verifier не смог отработать корректно"))
    if errors:
        for name, hint in errors:
            ws2.append((name, hint))
    else:
        ws2.append(("нет", ""))
    ws2["A1"].font = Font(bold=True)
    ws2["B1"].font = Font(bold=True)
    ws2.column_dimensions["A"].width = 24
    ws2.column_dimensions["B"].width = 110

    if details:
        ws3 = wb.create_sheet("Кейсы")
        keys = []
        for d in details:
            for k in d:
                if k not in keys:
                    keys.append(k)
        ws3.append(keys)
        for d in details:
            ws3.append([d.get(k) for k in keys])
        ws3["A1"].font = Font(bold=True)
        for i, k in enumerate(keys):
            longest = max([len(str(d.get(k, ""))) for d in details] + [len(str(k))])
            ws3.column_dimensions[ws3.cell(row=1, column=i + 1).column_letter] \
               .width = min(60, max(12, longest + 2))

    wb.save(path)
    return path


# Колонки журнала, которые код пишет сам (раскладка по заголовкам в append_journal).
JOURNAL_COLS = ["ts_utc", "mode", "task_id", "category", "scoring", "score",
                "passed", "hmb_sec", "model", "extension", "vscode", "cli",
                "python", "notes", "host", "workspace", "verifier_suspect",
                "num_turns", "agent_sec", "api_sec", "ttft_ms", "inference_geo",
                "speed", "cost_usd",
                "terminal_reason", "session_id",
                # batch mode (docs/batch-mode-design.md §5): харнес прогона,
                # заявленная модель и итоговые токены сессии. tokens_* и
                # model_requested заполняются с шага 1 (метрики из opencode
                # session export); шапку существующего журнала оператор
                # дописывает вручную — позиция колонок не важна, значения
                # раскладываются по заголовкам
                "agent", "model_requested", "tokens_in", "tokens_out",
                "tokens_reasoning", "tokens_cache_read", "tokens_cache_write"]

# Ручные колонки журнала — заполняет оператор, код в них не пишет; список нужен
# только чтобы создать их в шапке нового журнала (_new_journal_book).
JOURNAL_MANUAL_COLS = ["manual\nseconds", "manual\nz\ncredits", "manual\nz\nusd", "manual\nclaude\napi\nusd"]

JOURNAL_ALL_COLS = JOURNAL_COLS + JOURNAL_MANUAL_COLS


def _new_journal_book():
    """Новый журнал: лист «Журнал», шапка, ширины колонок, закреплённая шапка."""
    from openpyxl import Workbook
    from openpyxl.styles import Font
    wb = Workbook()
    ws = wb.active
    ws.title = "Журнал"
    ws.append(JOURNAL_ALL_COLS)
    for cell in ws[1]:
        cell.font = Font(bold=True)
    widths = {"A": 20, "B": 7, "C": 22, "D": 9, "E": 8, "F": 7, "G": 8,
              "H": 12, "I": 15, "J": 12, "K": 12, "L": 18, "M": 10, "N": 9,
              "O": 8, "P": 20, "Q": 8, "R": 30, "S": 60, "T": 9, "U": 9,
              "V": 9, "W": 8, "X": 10, "Y": 16, "Z": 38,
              "AA": 10, "AB": 18, "AC": 12, "AD": 12, "AE": 12, "AF": 12,
              "AG": 12, "AH": 10, "AI": 16, "AJ": 38, "AK": 14}
    for col, w in widths.items():
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "A2"
    return wb


def _usage_val(usage, *keys):
    """Первое ненулевое (not None) значение по списку ключей: имена полей
    usage у агентов различаются (claude — input_tokens/cache_read_input_tokens,
    opencode — input/cache.read); выравнивание делается на шаге 1 batch mode
    (docs/batch-mode-design.md), helper — страховка на переходный период.
    """
    for k in keys:
        v = usage.get(k)
        if v is not None:
            return v
    return None


def append_journal(rec):
    """Дописывает прогон строкой в общий excel-журнал results/journal.xlsx.

    Лист «Журнал» — одна строка на прогон, шапка создаётся при первом запуске.
    Значения раскладываются по заголовкам файла, так что колонки можно вручную
    переставлять и дополнять своими (новые строки придут с пустыми значениями).
    Версии из rec.versions и метрики CLI-прогона из rec.metrics разворачиваются
    в отдельные колонки. Если журнал заблокирован на запись (например, открыт
    в Excel) — при старте это ловит check_journal_writable(), а здесь, на случай
    блокировки прямо во время прогона, запись уходит во временный
    journal-DRAFT-<таймстемп>.xlsx. Возвращает путь или None (нет openpyxl).
    """
    try:
        from openpyxl import load_workbook
    except ImportError:
        print("внимание: openpyxl не установлен — запись в журнал пропущена "
              "(pip install openpyxl)")
        return None
    RESULTS_DIR.mkdir(exist_ok=True)
    versions = rec.get("versions") or {}
    m = rec.get("metrics") or {}
    usage = m.get("usage") or {}
    # версия CLI фактического агента (для opencode/zcode прогонов в колонке
    # cli раньше всегда была версия claude)
    cli_key = {"zcode": "zcode_cli", "opencode": "opencode_cli"}.get(rec.get("agent"))
    vals = {
        "ts_utc": rec.get("ts_utc"),
        "mode": rec.get("mode"),
        "task_id": rec.get("task_id"),
        "category": rec.get("category"),
        "scoring": rec.get("scoring"),
        "score": rec.get("score"),
        "passed": rec.get("passed"),
        "hmb_sec": rec.get("hmb_sec"),
        "model": rec.get("model") or versions.get("model"),
        "extension": versions.get("extension"),
        "vscode": versions.get("vscode"),
        "cli": (versions.get(cli_key) if cli_key else None) or versions.get("cli"),
        "python": versions.get("python"),
        "notes": rec.get("notes"),
        "host": rec.get("host") or host_name(),
        "workspace": rec.get("workspace"),
        "verifier_suspect": bool(rec.get("verifier_suspect")),
        "num_turns": m.get("num_turns"),
        "agent_sec": m.get("duration_sec"),
        "api_sec": m.get("api_sec"),
        "ttft_ms": m.get("ttft_ms"),
        "inference_geo": m.get("inference_geo"),
        "speed": m.get("speed"),
        "cost_usd": m.get("cost_usd"),
        "terminal_reason": m.get("terminal_reason"),
        "session_id": m.get("session_id"),
        # batch mode (docs/batch-mode-design.md §5): tokens_* и model_requested
        # заполняются с шага 1 — выравнивание имён usage на общий вид
        "agent": rec.get("agent"),
        "model_requested": rec.get("model_requested"),
        "tokens_in": _usage_val(usage, "input_tokens"),
        "tokens_out": _usage_val(usage, "output_tokens"),
        "tokens_reasoning": _usage_val(usage, "reasoning", "reasoning_tokens"),
        "tokens_cache_read": _usage_val(usage, "cache_read_input_tokens", "cache_read"),
        "tokens_cache_write": _usage_val(usage, "cache_creation_input_tokens", "cache_write"),
    }
    history_lost = False
    if JOURNAL.exists():
        try:
            wb = load_workbook(JOURNAL)
        except PermissionError:
            # журнал уже заблокирован (чтение тоже запрещено) — draft будет
            # только с этой записью, прежние строки остаются в основном журнале
            history_lost = True
            wb = _new_journal_book()
    else:
        wb = _new_journal_book()
    ws = wb.active
    if history_lost:
        ws.append([vals.get(c) for c in JOURNAL_ALL_COLS])
    else:
        # значения раскладываются по заголовкам файла, а не позиционно:
        # колонки можно вручную переставлять и дополнять своими
        header = [c.value for c in ws[1]]
        if header != JOURNAL_ALL_COLS:
            missing = [c for c in JOURNAL_COLS if c not in header]
            extra = [c for c in header if c and c not in JOURNAL_COLS]
            if missing:
                print(f"внимание: в журнале нет колонок ({', '.join(missing)}) "
                      f"— эти поля в новой строке не сохранены")
            if extra:
                print(f"свои колонки ({', '.join(extra)}) — в новых строках останутся пустыми")
        ws.append([vals.get(c) for c in header])
    try:
        wb.save(JOURNAL)
        return JOURNAL
    except PermissionError:
        draft = RESULTS_DIR / (f"journal-DRAFT-{datetime.now().strftime(WS_TS_FORMAT)}.xlsx")
        wb.save(draft)
        tail = ("вся история + эта запись" if not history_lost
                else "только эта запись, прежние строки остались в journal.xlsx")
        print(f"внимание: журнал заблокирован на запись (открыт в Excel?) — результат "
              f"записан во временный:\n  {draft}\n"
              f"  ({tail})\n"
              f"  после закрытия Excel перенеси данные в {JOURNAL.name}, а draft удали")
        return draft


def verify_task(task_id, workspace=None, notes=None, model=None, record=True,
                metrics=None, model_requested=None, quiet=False):
    task_dir, cfg = find_task(task_id)
    if workspace:
        ws = Path(workspace).resolve()
        if not ws.exists():
            die(f"workspace не найден: {ws}")
    else:
        ws = latest_workspace(task_id)
        if ws is None:
            die(f"workspace задачи {task_id} не найден (<таймстемп>-{task_id}); "
                f"сначала `run_manual {task_id}` или `run_cli {task_id}`")
    started = None
    mode = "manual"
    versions = None
    meta_model = None
    host = None
    meta = {}
    meta_path = ws / RUN_META_FILE
    if meta_path.exists():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        started = meta.get("started_utc")
        versions = meta.get("versions")
        mode = meta.get("mode") or "manual"
        meta_model = meta.get("model")
        host = meta.get("host")
    # у CLI-прогона точное время агента берём из лога сессии (артефакт workspace)
    metrics = dict(metrics or _parse_session(ws / CLI_SESSION_FILE)) or None
    if metrics and not metrics.get("model"):
        # opencode: обогащение из сохранённого session export (артефакт
        # .hmb-export.json) — работает и при verify отдельно от прогона
        export_path = ws / CLI_EXPORT_FILE
        if export_path.exists():
            try:
                export = json.loads(export_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                export = None
            if export:
                metrics = _enrich_metrics_opencode(metrics, export)
    if model:
        versions = dict(versions or snapshot_versions())
        versions["model"] = model
    else:
        # факт (opencode: session export; zcode: лог сессии) или заявленная
        model = (metrics or {}).get("model") or meta_model
    if model_requested is None:  # заявленная при запуске (--model/конфиг opencode)
        model_requested = meta.get("model")
    # hmb_sec — длительность прогона: у cli — собственный замер runner'а
    # (time.monotonic до/после subprocess.run, пишется в метаданные workspace
    # при run_cli); fallback — время агента из лога (старые cli-воркспейсы),
    # у manual — «от start до verify».
    hmb_sec = meta.get("hmb_sec")
    if hmb_sec is None and metrics and metrics.get("duration_sec") is not None:
        hmb_sec = metrics["duration_sec"]
    if hmb_sec is None and started:
        hmb_sec = round((datetime.now(timezone.utc)
                         - datetime.fromisoformat(started)).total_seconds())
    score, passed, tail, suspect, checks, details = run_verifier(task_dir, cfg, ws)
    rec = {
        "ts_utc": now_utc(),
        "mode": mode,
        "agent": meta.get("agent"),
        "task_id": task_id,
        "category": cfg.get("category"),
        "scoring": (cfg.get("verify") or {}).get("scoring"),
        "score": round(score, 4),
        "passed": passed,
        "hmb_sec": hmb_sec,
        "model": model or (versions or {}).get("model"),
        "model_requested": model_requested,  # заявленная при запуске (§5 доки batch mode)
        "versions": versions,
        "host": host or host_name(),
        "notes": notes,
        "workspace": str(ws),
        "verifier_suspect": suspect,
        "verifier_tail": tail,
        "checks": checks,
    }
    if metrics:
        rec["metrics"] = metrics
    if not quiet:
        print(("PASS " if passed else "FAIL ") + f"{task_id}  score={rec['score']}  [{rec['scoring']}]"
              + (f"  [{mode}]" if mode != "manual" else ""))
        if hmb_sec is not None:
            print(f"время: {int(hmb_sec) // 60} мин {int(hmb_sec) % 60} с")
        if suspect:
            print("внимание: verifier не смог отработать корректно — записан score=0")
        print()
        print(tail)
    report = write_excel_report(rec, checks, details)
    if report and not quiet:
        print()
        if details:
            print(f"детальные кейсы: {len(details)} (лист «Кейсы» в отчёте)")
        print(f"отчёт: {report}")
    # трасса решения из лога CLI-сессии — вне времени прогона, ошибка не фатальна
    from hmb_runner import trace as trace_mod
    trace_dir = trace_mod.write_trace_reports(ws, rec)
    if trace_dir and not quiet:
        print(f"трасса решения: {trace_dir / 'trace.html'} (+ trace.md)")
    if record:
        journal = append_journal(rec)
        if journal and not quiet:
            print()
            print(f"записано: {journal}")
    return rec


# ------------------------------------------------------------------ #
# этап audit: перепроверка вердикта verifier'а той же тестируемой LLM  #
# ------------------------------------------------------------------ #
AUDIT_TIMEOUT_MIN = 10              # лимит агента-аудитора
AUDIT_SESSION_BASE = ".hmb-audit"   # лог сессии аудита: .hmb-audit-<таймстемп>.jsonl
AUDIT_DIRNAME = "_audit"            # база имени: <таймстемп>_audit в workspace

# Инструменты zcode, отбираемые у аудитора (readonly): всё, чем можно
# изменять файлы, выполнять команды или порождать агентов; плюс
# AskUserQuestion — в headless отвечать некому (вектор зависания).
ZCODE_AUDIT_DISALLOWED = ["Bash", "Edit", "Write", "NotebookEdit", "Agent",
                          "AskUserQuestion", "Skill", "Workflow",
                          "EnterWorktree", "ExitWorktree",
                          "CronCreate", "CronDelete", "CronUpdate"]

# Deny-правила конфига opencode для аудита (readonly): запрет изменений
# файлов (edit/write/patch), shell, сабагентов, скиллов и выхода за
# пределы workspace. Deny действует всегда — даже при --auto.
OPENCODE_AUDIT_DENY = [
    {"action": "edit", "resource": "*", "effect": "deny"},
    {"action": "shell", "resource": "*", "effect": "deny"},
    {"action": "subagent", "resource": "*", "effect": "deny"},
    {"action": "skill", "resource": "*", "effect": "deny"},
    {"action": "external_directory", "resource": "*", "effect": "deny"},
    {"action": "execute", "resource": "*", "effect": "deny"},
]

AUDIT_PROMPT = """Ты — независимый аудитор автоматической системы проверки решений.

Материалы прогона — в каталоге {audit_dir}/:
- task.yaml — конфиг задачи: условие для участника (поле prompt), а также
  замысел и ПОЛНАЯ рубрика оценки со скрытой информацией (поле idea:
  особенности кода, правильные ответы, критерии начисления очков);
- verifier/ — исходный код проверяющего скрипта;
- verify_output.txt — результат проверки: score, зачтённые и проваленные
  проверки, хвост вывода;
- trace.md — трасса решения участника: действия агента и их вывод
  (копируется, если строилась на этапе verify).

В корне workspace — работа участника, которую проверяли.

Задача: установить, СПРАВЕДЛИВО ли проверяющая система оценила работу.
Порядок:
1. Изучи рубрику (task.yaml, поле idea) и код verifier'а (каталог verifier/).
2. Сопоставь их с фактическим содержимым работы в корне workspace.
3. Проверь сам код проверки: нет ли в нём ошибок (логика, регулярки,
   подсчёт очков, чтение файлов, граничные случаи), из-за которых работа
   могла быть оценена неверно — занижена или завышена.

Сессия аудита работает в режиме «только чтение»: инструменты записи файлов
и shell-команд у тебя отобраны — ничего не создавай и не изменяй, verifier
не запускай; работай только чтением. Изменения кода проверки лишь
ПРЕДЛАГАЙ в вердикте — применять их будет оператор, не ты.

Вердикт выведи финальным сообщением (целиком в последнем ответе), в формате:

# Вердикт
справедливо | несправедливо
# Обоснование
(со ссылками на рубрику, код verifier'а и содержимое работы)
# Что подправить в коде проверки
(только при "несправедливо": конкретные файлы, места и предлагаемые правки)

Финальное сообщение runner сохранит в {audit_dir}/audit.md — создавать
файлы не нужно и не получится.
Отвечай по-русски.
"""


def _prepare_audit(ws, audit_dir, task_dir, rec):
    """Складывает в <audit_dir> материалы для аудита вердикта.

    Каталог задаётся с таймстемп-префиксом вызывающим код (повторный audit
    не затирает прежний). task.yaml копируется целиком (рубрика со скрытой
    информацией в поле idea), плюс код verifier'а и вывод проверки.
    Возвращает путь к промпту аудита.
    """
    adir = audit_dir
    adir.mkdir(parents=True, exist_ok=True)
    checks = rec.get("checks") or []
    lines = [
        f"task: {rec.get('task_id')}",
        f"score: {rec.get('score')}",
        f"passed: {rec.get('passed')}",
        f"verifier_suspect: {rec.get('verifier_suspect')}",
        f"проверок: {len(checks)} всего, "
        f"{sum(1 for ok, _, _ in checks if ok)} ok, "
        f"{sum(1 for ok, _, _ in checks if not ok)} FAIL",
        "",
        "== полный хвост вывода verifier'а ==",
        rec.get("verifier_tail") or "(пусто)",
    ]
    (adir / "verify_output.txt").write_text("\n".join(lines), encoding="utf-8")
    shutil.copy2(task_dir / "task.yaml", adir / "task.yaml")
    vdir = task_dir / "verify"
    if vdir.exists():
        shutil.copytree(vdir, adir / "verifier", dirs_exist_ok=True)
    # трасса решения (если строилась на verify) — материал для аудитора,
    # у которого нет shell: состав действий агента виден из trace.md
    for td in sorted(ws.glob("*_verifier_reports"), reverse=True):
        trace = td / "trace.md"
        if trace.exists():
            shutil.copy2(trace, adir / "trace.md")
            break
    prompt = AUDIT_PROMPT.format(audit_dir=adir.name)
    prompt_path = ws / "_audit_prompt.txt"
    prompt_path.write_text(prompt, encoding="utf-8")
    return prompt_path


def _opencode_readonly_config(adir):
    """Конфиг opencode для аудита: пользовательский конфиг (если читается)
    плюс deny-правила OPENCODE_AUDIT_DENY (запрет edit/shell/subagent/skill
    и выхода за пределы workspace). Пишется в <adir>/opencode-readonly.json
    (артефакт аудита), путь подставляется в OPENCODE_CONFIG на время запуска.
    """
    path = adir / "opencode-readonly.json"
    cfg = {}
    try:
        loaded = json.loads(OPENCODE_CONFIG.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            cfg = loaded
    except (OSError, ValueError):
        pass
    cfg["$schema"] = "https://opencode.ai/config.json"
    cfg["permissions"] = OPENCODE_AUDIT_DENY
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2),
                    encoding="utf-8")
    return path


def _final_agent_text(path):
    """Полный финальный текст агента из stream-json лога (audit: вердикт).

    claude/zcode — поле result/response последнего события type="result";
    opencode — текст последнего события type="text". None, если текста нет.
    """
    if not path.exists():
        return None
    final, oc_text = None, None
    for ln in path.read_text(encoding="utf-8", errors="replace").splitlines():
        ln = ln.strip()
        if not ln:
            continue
        try:
            obj = json.loads(ln)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        t = obj.get("type")
        if t == "result":
            txt = str(obj.get("result") or obj.get("response") or "").strip()
            if txt:
                final = txt
        elif t == "text":
            txt = ((obj.get("part") or {}).get("text") or "").strip()
            if txt:
                oc_text = txt
    return final or oc_text


def audit_task(task_dir, cfg, ws, agent="claude", model=None, rec=None,
               timeout_min=None, checkpoint=True):
    """Этап audit: та же тестируемая LLM перепроверяет вердикт verifier'а.

    Проводится ПОСЛЕ выставления оценки, поэтому модели отдаются все скрытые
    материалы задачи (task.yaml с рубрикой, код verifier'а, полный вывод
    проверки). Промпт обезличен: не сообщается, кто выполнял работу.
    Ожидаемый результат — вердикт «справедливо / несправедливо»; при
    «несправедливо» — причины и советы, что подправить в коде проверки.
    Оценку этап не меняет: по итогам аудита оператор может доработать
    verifier и перезапустить verify вручную — новая запись допишется в журнал
    отдельной строкой (журнал только дописывается, старые записи не трогаются).
    Материалы и лог сессии пишутся с таймстемп-префиксом
    (<таймстемп>_audit/, .hmb-audit-<таймстемп>.jsonl), так что повторные
    аудиты не затирают прежние результаты; если цель с таким таймстемпом
    уже существует — die() с ошибкой (перезапись недопустима).

    Аудитор работает в режиме «только чтение» (readonly=True): инструменты
    записи и shell у него отобраны, поэтому править код он не может —
    изменения verifier'а только ПРЕДЛАГАЕТ в вердикте, применяет их оператор.
    Файл audit.md создаёт runner из финального сообщения агента; если агент
    каким-то образом создал audit.md сам — его файл приоритетен.

    checkpoint=False (audit_batch, §8) — без паузы фиксации расхода: в
    проходе аудита она одна на серию и делается вызывающим кодом (и только
    для не-opencode аудитора). Возвращает
    {metrics, timed_out, hmb_sec, audit_dir, audit_log} — расход аудитора
    для audit.jsonl.
    """
    rec = rec or {}
    limit = timeout_min or AUDIT_TIMEOUT_MIN
    ts = datetime.now().strftime(WS_TS_FORMAT)
    audit_dir = ws / f"{ts}{AUDIT_DIRNAME}"
    log_name = f"{AUDIT_SESSION_BASE}-{ts}.jsonl"
    if audit_dir.exists() or (ws / log_name).exists():
        die(f"каталог аудита или лог с таким таймстемпом уже существует:\n"
            f"  {audit_dir}\n  {ws / log_name}\n"
            f"  (два audit в одну секунду?) — повтори команду чуть позже")
    print()
    print("=" * 70)
    print(f"этап audit: перепроверка вердикта агентом ({agent}), лимит {limit} мин, "
          f"режим «только чтение» (правки только предлагаются)")
    print(f"  материалы: {audit_dir} (task.yaml с рубрикой, код verifier'а, "
          f"вывод проверки, трасса решения); повторный запуск не затирает прежний")
    print(f"  лог сессии аудита: {ws / log_name}")
    print("=" * 70)
    print()
    if checkpoint:
        usage_checkpoint()
    prompt_path = _prepare_audit(ws, audit_dir, task_dir, rec)
    print(f"промпт аудита: {prompt_path}")
    extra_env = None
    if agent == "opencode":  # deny-правила edit/shell — конфигом на этот запуск
        extra_env = {"OPENCODE_CONFIG": str(_opencode_readonly_config(audit_dir))}
    metrics, timed_out, hmb_sec = run_cli_agent(
        cfg, ws, model=model, timeout_min=limit,
        agent=agent, prompt_name="_audit_prompt.txt", log_name=log_name,
        readonly=True, extra_env=extra_env)
    print()
    if metrics.get("num_turns") is not None:
        print(f"аудит: {metrics['num_turns']} шагов, {metrics.get('duration_sec')} с")
    audit_md = audit_dir / "audit.md"
    if not audit_md.exists():
        # у аудитора нет инструментов записи — вердикт приходит финальным
        # сообщением; runner сохраняет его в audit.md
        final = _final_agent_text(ws / log_name)
        if final:
            audit_md.write_text(final.rstrip() + "\n", encoding="utf-8")
            print(f"вердикт (финальное сообщение агента) сохранён в {audit_md}")
    if audit_md.exists():
        print()
        print(f"вердикт ({audit_md}):")
        print("-" * 70)
        print(audit_md.read_text(encoding="utf-8", errors="replace"))
        print("-" * 70)
    else:
        excerpt = (metrics.get("result_excerpt") or "").strip()
        print(f"внимание: audit.md не создан"
              + (f" — финальный текст агента:\n{excerpt}" if excerpt else ""))
    if timed_out:
        print(f"внимание: аудитор не уложился в {limit} мин")
    print()
    print("по итогам аудита: доработай verifier (если нужно) и перезапусти "
          f"`python -m hmb_runner verify {cfg.get('id')} --workspace \"{ws}\"` — "
          "исправленная оценка допишется в журнал отдельной строкой")
    return {"metrics": metrics, "timed_out": timed_out, "hmb_sec": hmb_sec,
            "audit_dir": str(audit_dir), "audit_log": str(ws / log_name)}


def sanity_task(task_id):
    """Санити задачи: эталонное решение обязано набрать score = 1.0.

    y2026-hmb-workspaces/_sanity/<task-id> — служебная папка, без таймстемпа в имени.
    """
    task_dir, cfg = find_task(task_id)
    sol = task_dir / "solution"
    if not sol.exists():
        die(f"у задачи {task_id} нет solution/")
    ws = WORKSPACES_DIR / "_sanity" / task_id
    _fresh_workspace(ws, task_dir)
    for p in sol.rglob("*"):
        if p.is_file():
            dst = ws / p.relative_to(sol)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dst)
    score, passed, tail, suspect, _, _ = run_verifier(task_dir, cfg, ws)
    ok = passed and not suspect
    print(("SANITY PASS " if ok else "SANITY FAIL ") + f"{task_id}  score={round(score, 4)}")
    if not ok:
        print(tail)
        print(f"(workspace санити сохранён для разбора: {ws})")
    return ok


def list_tasks():
    print(f"{'id':30}{'category':10}{'difficulty':11}{'min':>4}  scoring")
    for c in all_tasks():
        v = c.get("verify") or {}
        print(f"{c.get('id', '?'):30}{str(c.get('category', '')):10}"
              f"{str(c.get('difficulty', '')):11}{str(c.get('time_limit_min', '')):>4}  "
              f"{v.get('scoring', '')}")
