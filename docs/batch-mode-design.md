# HMB: batch mode — дизайн фичи

> Статус: реализация завершена (2026-12-17): шаги 1–4 сделаны и проверены
> живыми прогонами. Из плана §11 остался только контрольный прогон на
> реальной матрице (шаг 5) — на усмотрение оператора.
>
> UPD 2026-12-26: `--agent` расширен на claude и zcode (§3), открытый
> вопрос «Сравнимость с claude/zcode» закрыт (§12).

## 1. Мотивация

`run_cli` измеряет одну ячейку (задача × модель) за запуск, и при каждом
запуске оператор вручную фиксирует расход (`usage_checkpoint`) — так
сравнивать модели сериями практически невозможно. У opencode (проверено на
v2.4.4) весь расход прогона отдаётся самим CLI, поэтому для него batch mode
может работать без оператора:

- `opencode session export <sessionID>` — JSON сессии: фактическая модель,
  итоговые токены сессии, стоимость, статус завершения, тайминги, разбивка
  по сообщениям;
- `opencode stats --models --json` — агрегат по моделям за период (кросс-чек
  сумм по прогонам).

## 2. Данные opencode (факты, v2.4.4)

События `opencode run --format json` (то, что сейчас пишется в
`.hmb-session.jsonl`): `step_start / text / step_finish / tool_use / ...`.
В `step_finish.part` — `tokens {input, output, reasoning, cache{read, write}}`
и `cost`, но **токены относятся к шагу**, а модели в событиях нет вообще.
Идентификатор сессии есть в каждом событии (`sessionID`).

`opencode session export <sessionID>`:

```jsonc
{
  "info": {
    "model": { "id": "...", "providerID": "opencode", "variant": "default" },
    "tokens": { "input": 3564, "output": 7, "reasoning": 129,
                "cache": { "read": 3456, "write": 0 } },   // итог сессии
    "cost": 0,
    "outcome": "succeeded",                                 // статус завершения
    "time": { "created": ..., "busy": ..., "idle": ... }    // busy→idle ≈ время работы
  },
  "messages": [   // per-message: модель, токены, стоимость, тайминги
    { "type": "assistant", "model": {...}, "tokens": {...}, "cost": 0,
      "time": { "created": ..., "firstToken": ..., "completed": ... } }
  ]
}
```

Из этого дополнительно извлекается:

- **фактическая модель** (`info.model`) — то, что реально отвечало, а не то,
  что было в `--model`/конфиге на момент старта;
- **итоговые токены сессии** (сейчас runner берёт токены последнего
  `step_finish` — дефект: это доля последнего шага, не сумма);
- **ttft_ms** — `time.firstToken − time.created` первого assistant-сообщения
  (сейчас у opencode всегда `null`);
- **duration** — `info.time.busy → idle` (сейчас первый→последний event,
  что обрезает подготовку до первого события);
- **разбивка по моделям** — группировка `messages[]` по `msg.model`
  (страховка, если провайдер подменил модель или сессия тронула вторую).

Полный export сохраняется в workspace как `.hmb-export.json` (артефакт
прогона, рядом с `.hmb-session.jsonl`).

## 3. CLI

```
python -m hmb_runner run_batch (--suite <name|path> | --tasks <id...>)
                               [--agent opencode|claude|zcode]
                               --models <provider/model... | имя модели claude>
                               # zcode: --models не задают (§3)
        [--repeat N] [--timeout-min N] [--no-record] [--audit]
        [--max-cost-usd X] [--dry-run] [--resume <batch-dir>]
```

Или всё в одном spec-файле (для повторяемых серий):

```
python -m hmb_runner run_batch --spec suites/batch-2026-12-oc.yaml
```

```yaml
# suites/batch-2026-12-oc.yaml
name: oc-winter-matrix
agent: opencode            # opencode | claude | zcode (zcode — без models:, §3)
tasks:                     # или suite: core (имя файла из suites/)
  - xls-002-sentiment
  - code-002-chart-draw-tools-v2
models:
  - opencode/glm-5
  - opencode/deepseek-v4.1-flash-free
repeat: 1                  # прогонов на ячейку (для медиан/pass@k — 3+)
timeout_min: 20            # единый лимит ячейки (иначе time_limit_min задачи)
audit: false               # см. §8
max_cost_usd: 5.0          # аварийный стоп по бюджету
```

`--agent` — opencode (по умолчанию) | claude | zcode (сделано 2026-12-26).
Расход каждой ячейки считается из её же лога сессии, чекпоинты серии
не нужны:

- **opencode** — `models` = `provider/model`, round-robin; метрики из
  session export (§5);
- **claude** — `models` = имена моделей claude (например
  `glm-5.3-flash[1m]`), round-robin как у opencode; токены и `cost_usd` —
  из result-события (`usage`, `total_cost_usd`); факт-модель и разбивка по
  моделям — из `modelUsage` того же события. **Оговорка**: `total_cost_usd`
  CLI считает по прайсу Anthropic (Opus) — для GLM величина **условная**,
  к кредитам z.ai отношения не имеет (в state пишется как есть);
- **zcode** — `models` запрещены: у headless `zcode -p` нет флага --model,
  модель (и effort) фиксируется в конфиге ZCode
  (`~/.zcode/v2/provider_config.json`, `defaultModelSelection`). Матрица =
  задачи × [модель из конфига] × repeat; конфиг без модели — отказ до
  старта (fail fast). Заявленная = конфиг на момент старта, факт — из
  лога сессии (turn.started → modelSelection). Токены — из result-события;
  cost zcode не отдаёт (в state/сводках прочерк). Мультимодельное сравнение
  — отдельные батчи с переключением `/model` между ними.

Матрица = задачи × модели × repeat. Порядок обхода — round-robin по моделям
внутри каждой (repeat, задачи): дрейф условий машины во время серии
(фон, троттлинг провайдера) бьёт по всем моделям одинаково, а не по одной.
`--dry-run` печатает матрицу и выходит. Между запусками пауза ≥ 1 с
(коллизия имени workspace «два старта в одну секунду»).

## 4. Алгоритм

Preflight: `check_journal_writable`, snapshot версий, проверка CLI выбранного
агента в PATH (claude / zcode: node+ZCODE_CJS или zcode; opencode);
спецификация нормализуется в список ячеек и пишется в каталог батча
(§6) как `batch.yaml` — он же журнал намерения для `--resume`.

Ячейка = обычный `run_cli_task`: чистый workspace, промпт, headless
`opencode run --format json --auto --thinking [--model ...]` (без
`usage_checkpoint`), затем verifier и запись в `journal.xlsx`. Отличия
batch-обвязки:

1. после прогона runner вызывает `opencode session export <sessionID>`
   и кладёт `.hmb-export.json` в workspace; метрики обогащаются из export
   (§2). Ключевой момент: `sessionID` для export берётся из первого события
   лога (родительская сессия), не из последнего (сабагентные события
   перебивают);
2. к команде opencode добавляются `--title "hmb <batch> <task> <model>"`
   и `--archived` (прогоны не замусоривают список сессий; совместимость
   `--archived` × export проверить на шаге 1, fallback — только `--title`);
3. строка результата дописывается в `state.jsonl` батча (§6) сразу после
   завершения ячейки — крах батча посреди серии не теряет готовое;
4. ошибка одной ячейки (CLI упал, провайдер недоступен, verifier сломан)
   не останавливает серию: статус в `state.jsonl`, следующая ячейка;
   таймаут ячейки — обычный механизм `run_cli_agent`.

Бюджет: перед каждой ячейкой сравнивается накопленная `cost_usd` батча с
`max_cost_usd` (0 = без лимита) — превышение мягко останавливает серию
(«остановлено по бюджету после N прогонов»). Ctrl+C: дописать state,
остановиться, напечатать подсказку `--resume`.

## 5. Метрики ячейки (opencode)

| поле журнала | сейчас | станет (источник) |
|---|---|---|
| `model` | `--model` или конфиг на момент старта | факт: `export.info.model` (`providerID/id`, `#variant` если не default); заявленная — в `.hmb-run.json` (`model_requested`) |
| `usage` (токены) | последний `step_finish` — дефект | итог сессии: `export.info.tokens` |
| `cost_usd` | сумма `step_finish.cost` (ок) | `export.info.cost` |
| `ttft_ms` | `null` | 1-е assistant-сообщение: `firstToken − created` |
| `duration_sec` | 1-й→последний event | `export.info.time.busy → idle` |
| `num_turns` | счёт `step_finish` | без изменений |
| `terminal_reason` | `error`-событие | `export.info.outcome` (+ error-событие при ошибке) |

Правка сквозная (полезна и одиночному `run_cli`): шаг 1 фичи — обогащение
метрик из export в `run_cli_agent`, отдельно от batch-цикла.

Колонки journal.xlsx — утверждены оператором 2026-12-17, добавлены в
`JOURNAL_COLS` в коде (сделано). Шапку существующего журнала оператор
дописывает вручную; позиция колонок не важна — значения раскладываются по
заголовкам:

- `agent` — харнес прогона: claude | zcode | opencode (ручные прогоны —
  пусто); сейчас агент в журнале не виден вовсе;
- `model_requested` — модель из `--model`/конфига на момент старта
  (заполняется с шага 1);
- `tokens_in / tokens_out / tokens_reasoning / tokens_cache_read /
  tokens_cache_write` — итог сессии (заполняются с шага 1; до того пустые).

Замечание: колонка `cli` сейчас всегда показывает версию claude-CLI; в шаге 1
перейти на версию фактического агента (`versions.opencode_cli` /
`versions.zcode_cli`).

### 5.1 Сабагенты: детальный учёт (решение оператора: логировать детально)

Сессии сабагентов opencode — отдельные (дочерние) сессии; гарантий, что
export родителя включает их сообщения/токены, нет. План:

1. **Шаг 1, проверка**: задача с сабагентами (task-инструмент) → сравнить
   export родителя, сумму `step_finish` лога и дельту
   `opencode stats --models --json` до/после. По разнице видно, где живут
   токены сабагентов;
2. **Runner после прогона**: перечисляет дочерние сессии и экспортирует
   каждую в `<workspace>/.hmb-export-sub-<childID>.json` — детальный
   артефакт (модель, токены, стоимость, сообщения);
3. **Агрегат**: `tokens_by_model` `{provider/model: {in/out/reasoning/cache,
   cost}}` по родителю + детям → в `metrics`, `state.jsonl`, summary;
   journal получает только плоские итоги (`tokens_*`), разбивка по моделям —
   в артефактах и state;
4. `num_turns` = шаги родителя; в metrics добавляется
   `subagent_sessions: N` (и шаги сабагентов, если видны в логе).

Как перечислять дочерние сессии: `opencode api` к фоновому сервису (список
сессий с parentID) или чтение его SQLite (`opencode.db`) в режиме только
чтение; выбрать по факту на шаге 1 (api стабильнее, db-схема непубличная).
Если дети недоступны ни так, ни через export родителя — fallback-оценка:
сумма `step_finish` чужих `sessionID` из `.hmb-session.jsonl` (они в stdout
прогона видны, у каждого события свой `sessionID`).

## 6. Каталог батча и resume

```
results/batch-<ГГГГММДДТЧЧММСС>/
  batch.yaml      # нормализованная спецификация: все ячейки в порядке обхода
  state.jsonl     # строка на завершённую ячейку (дозапись)
  summary.jsonl   # агрегаты task × model (score/время/токены/стоимость/pass@1)
  summary.xlsx    # человекочитаемая матрица (§7)
```

`state.jsonl`-строка: `{seq, task_id, model, repeat, workspace, status
(ok|timed_out|error), score, passed, checks, verifier_tail, hmb_sec,
model_actual, tokens{...}, tokens_by_model, cost_usd, error}`.
`checks`/`verifier_tail` хранятся, чтобы отдельный проход аудита (§8) мог
работать по одной только записи батча, без повторного verify.

`--resume results/batch-<ts>`: перечитывает `batch.yaml` + `state.jsonl`,
докручивает недостающие ячейки (workspace ячейки уже существует — пропуск;
нет — запуск). Повторный батч с той же спецификацией — новый каталог
(история не перезаписывается, как и везде).

## 7. Сводный отчёт

Консоль по ходу: `[3/8] xls-002-sentiment × opencode/glm-5 (rep 1) →
PASS score=1.0, 356 с, 41k tok, $0.04`; в конце — матрица score и итоги
(ok/ошибки, суммарные токены и стоимость, время серии).

`summary.xlsx` (лист «Матрица»; в духе отчёта прогона):

- блоки task × model для: score (+PASS/FAIL), медиана `hmb_sec`, медиана
  шагов, суммарные токены, суммарная стоимость; при repeat ≥ 3 — медиана и
  pass@1 (доля score=1.0);
- лист «Прогоны» — long-format: строка на ячейку (для ручных срезов);
  лист «Ошибки» — статусные ячейки с причиной.

Пустая ячейка (ошибка/недокрученный батч) видна как прочерк — не путать
с score=0.

## 8. Audit: в батче выключен, отдельный проход `audit_batch` (решение оператора)

В batch audit по умолчанию **выключен** (флаг `--audit` / `audit: true`):
аудит удваивает время и расход серии, а назначение батча — измерительная
матрица. Решение оператора: перепроверка вердиктов — отдельный проход
`audit_batch` по уже завершённому батчу, где **харнес и модель аудитора
задаёт оператор** (могут отличаться от измеряемых).

```
python -m hmb_runner audit_batch <batch-dir> --agent claude|zcode|opencode
        [--model <provider/model>] [--limit N] [--only-fail] [--fresh]
        [--include-broken] [--timeout-min N]
```

- **Выборка ячеек**: из `state.jsonl` берутся ячейки со статусом `ok`
  (verifier отработал; и PASS, и FAIL по score); `timed_out`/`error` —
  только с `--include-broken` (аудит обломка малополезен). `--only-fail` —
  только FAIL-ячейки (самое интересное для проверки verifier'а); `--limit N`
  — бюджет по числу аудитов. Ячейки, у которых в workspace уже есть каталог
  `<ts>_audit/`, пропускаются, `--fresh` — принудительно повторить.
- **Механика** — существующий `audit_task`: он уже принимает `agent` и
  `model` аудитора и работает в режиме «только чтение» (readonly), вердикт —
  финальное сообщение → `audit.md` в `<workspace>/<ts>_audit/`. Промпт
  обезличен — «та же LLM» ему не требуется: аудитором может быть любой
  харнес/модель.
- **Расход аудитора** учитывается отдельно от измеряемой ячейки (не
  смешивать!). У opencode-аудитора — автоматически (export лога аудита);
  у claude/zcode аудитора — расход на дашборде фиксирует оператор: **один**
  `usage_checkpoint` в начале прохода (не N пауз), разница до/после — в
  `audit.jsonl`. Расход аудитора в журнал прогонов не пишется (журнал — про
  измеряемые ячейки), живёт в `audit.jsonl` и в сводке прохода.
- **audit.jsonl** (в каталоге батча, дозапись): `{ts_utc, workspace,
  task_id, model_run, status_run, agent_audit, model_audit, verdict
  (справедливо|несправедливо|unknown), audit_dir, audit_log, tokens,
  cost_usd, hmb_sec, timed_out}`. Вердикт парсится из audit.md (первая
  строка секции «# Вердикт»; «несправедливо» проверять раньше
  «справедливо» — слово-подстрока).
- **Итог прохода**: консоль — счётчик вердиктов (справедливо /
  несправедливо / unknown), список несправедливых вердиктов с путями к
  audit.md; напоминание: при «несправедливо» оператор дорабатывает verifier
  и перезапускает `verify --workspace <dir>` вручную (журнал дописывается
  новой строкой, старые не трогаются).

В сводку батча (summary.xlsx) при наличии аудитов добавляется лист «Аудит»
(task × model → вердикт последнего аудита ячейки).

## 9. Безопасность

Прогон каждой ячейки — это тот же `--auto`-режим opencode: shell и запись
файлов без подтверждений. Батч печатает существующий WARNING один раз на
серию (и повторяет краткое напоминание в строке каждой ячейки), рекомендация
изоляции — как в `run_cli`. `run_cli_task` получает «тихий» режим вывода,
чтобы не дублировать шапку прогона N раз: батч сам печатает компактную
строку ячейки.

## 10. Правки по коду (набросок)

- `core.py`
  - `run_cli_agent`: после прогона opencode — export сессии →
    `.hmb-export.json`; слияние метрик (§5); флаги `--title`/`--archived`;
    первый `sessionID` лога; «тихий» режим;
  - `_parse_session`: opencode — сумма токенов шагов вместо последнего
    (fallback, когда export недоступен), duration из событий как fallback;
  - новое: `load_batch_spec`, `run_batch` (матрица, round-robin, state,
    бюджет, resume), `write_batch_summary` (jsonl + xlsx), `audit_batch`
    (§8) с парсингом вердикта из audit.md;
  - `JOURNAL_COLS`: **сделано** — `agent`, `model_requested`, `tokens_in`,
    `tokens_out`, `tokens_reasoning`, `tokens_cache_read`,
    `tokens_cache_write` (шапку journal.xlsx оператор дописывает вручную);
  - `usage_checkpoint` в batch-пути не вызывается (для opencode расход
    автоматический; чекпоинт остаётся в `run_manual`/`run_cli`).
- `__main__.py`: сабпарсеры `run_batch` (§3) и `audit_batch` (§8).
- `README.md`: раздел batch mode; `BACKLOG.md`: запись.

Оценка: шаг 1 (export-метрики) ≈ 50 строк; ядро `run_batch` ≈ 150;
summary ≈ 100; resume/budget ≈ 80.

## 11. Порядок работ

1. **Шаг 1 — export-метрики** (независимая ценность для `run_cli`):
   `.hmb-export.json`, фактическая модель, итоговые токены, `ttft_ms`,
   `duration_sec`, `model_requested`, версия фактического агента в колонке
   `cli`; проверки шага 1: сабагенты (§5.1), `--archived` × export.
2. **Шаг 2 — ядро `run_batch`**: spec/флаги, round-robin, state.jsonl
   (с `checks`/`verifier_tail` — материал для аудита), консоль, ошибки
   ячейки.
3. **Шаг 3 — summary**: jsonl + xlsx-матрица (+ лист «Аудит» при наличии).
4. **Шаг 4 — эксплуатация**: `--resume`, `--max-cost-usd`, `--audit`,
   тихий режим `run_cli_task`, `audit_batch` (§8).
5. **Шаг 5 — контрольный прогон**: `sanity --all` после правок журнала;
   контрольный батч 1 задача × 2 модели × 1 repeat на free-моделях.

## 12. Ограничения и открытые вопросы

- **Сабагенты opencode**: попадают ли их токены в export родительской
  сессии — проверить на шаге 1 (план учёта готов: §5.1; fallback — сумма
  `step_finish` чужих `sessionID` из лога).
- **`--archived` × `session export`**: **проверено 2026-12-17** — export
  архивной сессии работает, `--archived` включён в `run_cli` (в batch — по
  умолчанию тем более).
- **Перечисление сабагентов**: `opencode api session.list` отдаёт `parentID` —
  механизм перечисления дочерних сессий подтверждён; живой счёт токенов
  сабагентов (сравнение export родителя / шагов лога / дельта stats) —
  при контрольном батче (§11 шаг 5).
- **Сравнимость с claude/zcode**: **решено 2026-12-26** — batch расширен на
  claude и zcode (§3): каждый агент несёт расход в своём логе сессии, ячейка
  — тот же `run_cli_task`, чекпоинты не нужны. В одной серии харнес один
  (ячейки разных агентов не смешиваем: у claude cost условный, у zcode cost
  нет — прямое денежное сравнение возможно только внутри одного агента);
  сравнение агентов — между батчами по score/времени/токенам.
- **Параллельность ячеек** (`--parallel N`): v2; на одной машине шумит
  `hmb_sec`, journal вынужденно последовательный — ценность сомнительна.
- **Розничная цена ячейки**: у бесплатных моделей `cost=0` — бюджетный
  лимит не срабатывает; ограничение только по токенам не делаем (v1).
