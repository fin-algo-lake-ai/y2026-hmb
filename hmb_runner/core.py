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
    input("  затем нажмите Enter для продолжения ")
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
            oc["session_id"] = obj.get("sessionID") or oc.get("session_id")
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
                oc["usage"] = {  # токены последнего шага (у opencode токены считаются на сообщение)
                    "input_tokens": tok.get("input"),
                    "output_tokens": tok.get("output"),
                    "cache_read_input_tokens": cache.get("read"),
                    "cache_creation_input_tokens": cache.get("write"),
                }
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
                "result_excerpt": (obj.get("result") or "").strip()[:300] or None,
            }
    if not metrics and oc.get("session_id"):
        # opencode: финального result-события нет — metrics собираются из
        # накопителя (длительность — по timestamps первого/последнего события)
        dur = None
        if oc.get("t_first") and oc.get("t_last") and oc["t_last"] >= oc["t_first"]:
            dur = round((oc["t_last"] - oc["t_first"]) / 1000, 1)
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
            "usage": oc.get("usage") or {},
            "terminal_reason": oc.get("terminal_reason"),
            "model": None,  # модель в события json не включает — из --model/конфига
            "result_excerpt": (oc.get("result_text") or "")[:300] or None,
        }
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
    metrics = _parse_session(ws / CLI_SESSION_FILE)
    if metrics.get("duration_sec") is None:  # zcode длительность иногда не отдаёт
        metrics["duration_sec"] = round(wall_sec, 1)
    if timed_out:
        metrics["timed_out"] = True
    return metrics, timed_out, round(wall_sec, 1)


def run_cli_task(task_id, model=None, notes=None, timeout_min=None,
                 force=False, record=True, agent="claude", skip_audit=False):
    """Автоматический прогон: workspace + headless-агент + verifier + журнал."""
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
        # фактическая модель будет взята из лога сессии после прогона
    elif agent == "opencode":
        if not model:
            model = opencode_default_model()  # фиксируем модель в метаданных прогона
    meta = {"task_id": task_id, "started_utc": now_utc(), "host": host_name(),
            "versions": versions, "model": model, "mode": "cli", "agent": agent}
    (ws / RUN_META_FILE).write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    prompt = (cfg.get("prompt") or "").rstrip() + "\n"
    (ws / "_prompt.txt").write_text(prompt, encoding="utf-8")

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
    print()
    if metrics.get("num_turns") is not None:
        print(f"агент: {metrics['num_turns']} шагов, "
              f"{metrics.get('duration_sec')} с, "
              f"terminal_reason={metrics.get('terminal_reason')}")
    print(f"время (замер runner'а): {hmb_sec} с")
    model = model or metrics.get("model")  # zcode: модель из лога сессии
    rec = verify_task(task_id, workspace=str(ws), notes=notes, model=model,
                      record=record, metrics=metrics)
    if not skip_audit:
        audit_task(task_dir, cfg, ws, agent=agent, model=model, rec=rec)
    return rec.get("passed")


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
                "terminal_reason", "session_id"]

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
              "AA": 10, "AB": 16, "AC": 38}
    for col, w in widths.items():
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "A2"
    return wb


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
        "cli": versions.get("cli"),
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
                metrics=None):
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
    if model:
        versions = dict(versions or snapshot_versions())
        versions["model"] = model
    else:
        model = meta_model  # модель из метаданных прогона (run_cli --model)
    # у CLI-прогона точное время агента берём из лога сессии (артефакт workspace)
    metrics = dict(metrics or _parse_session(ws / CLI_SESSION_FILE)) or None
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
    print(("PASS " if passed else "FAIL ") + f"{task_id}  score={rec['score']}  [{rec['scoring']}]"
          + (f"  [{mode}]" if mode != "manual" else ""))
    if hmb_sec is not None:
        print(f"время: {int(hmb_sec) // 60} мин {int(hmb_sec) % 60} с")
    if suspect:
        print("внимание: verifier не смог отработать корректно — записан score=0")
    print()
    print(tail)
    report = write_excel_report(rec, checks, details)
    if report:
        print()
        if details:
            print(f"детальные кейсы: {len(details)} (лист «Кейсы» в отчёте)")
        print(f"отчёт: {report}")
    # трасса решения из лога CLI-сессии — вне времени прогона, ошибка не фатальна
    from hmb_runner import trace as trace_mod
    trace_dir = trace_mod.write_trace_reports(ws, rec)
    if trace_dir:
        print(f"трасса решения: {trace_dir / 'trace.html'} (+ trace.md)")
    if record:
        journal = append_journal(rec)
        if journal:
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
               timeout_min=None):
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
    print(f"  перед стартом — пауза фиксации расхода; лог сессии аудита: "
          f"{ws / log_name}")
    print("=" * 70)
    print()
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
