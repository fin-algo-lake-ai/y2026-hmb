# y2026-hmb — HMB: Harness–Model Benchmark

Бенчмарк связок «harness + модель» на практических задачах: программирование,
терминал, Excel. Дизайн: [docs/bench-001-proposal.md](docs/bench-001-proposal.md),
batch mode: [docs/batch-mode-design.md](docs/batch-mode-design.md).

## TL;DR

Бенчмарк «harness + модель»: задача = промпт + стартовое окружение + verifier; каждый прогон = чистый workspace + строка в `results/journal.xlsx`.

```
python -m hmb_runner sanity --all                                               # verifier'ы целы — перед серией
python -m hmb_runner run_cli <task> --agent opencode --model opencode/<model>            # один прогон, всё само: агент → verify → журнал → audit
python -m hmb_runner run_batch --suite core --models opencode/<m1> opencode/<m2> --repeat 3 # матрица задачи × модели → results/batch-*/
python -m hmb_runner audit_batch results/batch-<ts> --agent opencode            # аудит вердиктов готовой серии, аудитор — любой
python -m hmb_runner run_manual <task>   →   python -m hmb_runner verify <task> # руками из панели VSCode
```

Агент всегда работает без подтверждений (shell, запись файлов) — гоняйте в изоляции.

## 1. Требования

- Python 3.9+, PyYAML, openpyxl (журнал и отчёты).
- CLI агента, которого гоняете: `claude`, `zcode` или `opencode` в PATH.
- Для `run_manual` — VSCode с расширением Claude Code.
- Все команды — из корня репозитория.

```
python -m hmb_runner list           # задачи
python -m hmb_runner snapshot       # версии расширения / VSCode / CLI / python
python -m hmb_runner sanity --all   # verifier'ы проходят эталонные решения (exit 0/2)
```

Готовность машины к серии и установка CLI харнесов фиксированной версии
(Windows Git Bash и Ubuntu, одинаковые команды):

```
bash launch__check_current_env.sh                       # диагностика: [XX] чинить, [!!] внимание
bash launch__install_harness_cli_version.sh --list      # проверенные версии (claude, opencode)
bash launch__install_harness_cli_version.sh claude 2.1.301   # установка через npm
```

## 2. Шпаргалка

| Команда             | Что делает                                                                         | Токены / стоимость                                                |
| ------------------- | ---------------------------------------------------------------------------------- | ----------------------------------------------------------------- |
| `run_manual <task>` | чистый workspace + промпт для панели VSCode; агент гоняется руками, затем `verify` | вручную (`/cost`, таймер)                                         |
| `run_cli <task>`    | headless-агент → verifier → журнал → audit                                         | claude/zcode — вручную (пауза-чекпоинт); opencode — автоматически |
| `run_batch …`       | матрица «задачи × модели × repeat» одной серией (opencode/claude/zcode)            | автоматически из лога ячейки (см. 4.3)                            |
| `audit_batch <dir>` | отдельный проход аудита по готовому батчу (харнес/модель аудитора — любые)         | opencode — автоматически; claude/zcode — один чекпоинт на проход  |
| `verify <task>`     | verifier по workspace → журнал + отчёт + трасса                                    | —                                                                 |

## 3. Как устроен прогон (любой режим)

1. **Workspace** — чистая копия `tasks/<category>/<task>/env/` в
   `../y2026-hmb-workspaces/<ГГГГММДДТЧЧММСС>-<task-id>` (локальное время, до
   секунды; повторные прогоны не затирают друг друга).
2. **Агент** получает промпт из `task.yaml`, работает до завершения или до
   лимита `time_limit_min` задачи (`--timeout-min` перекрывает).
3. **Verifier** (`verify/` задачи) смотрит только конечное состояние workspace,
   печатает `SCORE: <0..1>`; score = 1.0 → PASS.
4. **Запись**: строка в общий журнал + индивидуальный отчёт + трасса решения.

Агент всегда запускается **без подтверждений** (`--dangerously-skip-permissions`
/ режим yolo / `--auto`): shell и запись файлов свободны, ограничение — только
таймаут. Рекомендуется изоляция (контейнер/VM).

## 4. Команды

### 4.1 run_manual — прогон руками из панели VSCode

```
python -m hmb_runner run_manual <task-id> [--force]
```

Разворачивает workspace, снимает версии, печатает промпт (он же в
`<workspace>/_prompt.txt`) и строку `code "<workspace>"`. Дальше вручную:
открыть workspace, зафиксировать токены, запустить промпт в панели вместе с
таймером, дождаться конца, затем:

```
python -m hmb_runner verify <task-id> [--notes "…"] [--model <модель в панели>] [--no-record]
```

`verify` без `--workspace` берёт самый свежий workspace задачи. Время по
таймеру и токены оператор вносит в ручные колонки журнала сам.

### 4.2 run_cli — один headless-прогон

```
python -m hmb_runner run_cli <task-id> [--agent claude|zcode|opencode] [--model <model>]
                             [--timeout-min N] [--notes "…"] [--skip-audit] [--no-record] [--force]
```

Делает всё сам: workspace → агент → verifier → журнал → отчёт/трасса →
audit (по умолчанию вкл; `--skip-audit` — выключить). Перед стартом — пауза
«запишите токены» (Enter); в неинтерактивном stdin пауза пропускается.

| `--agent`            | `--model`                                                                    | Откуда токены/стоимость и факт-модель                                                                                                                        |
| -------------------- | ---------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `claude` (по умолч.) | имя модели claude                                                            | финальное событие `claude -p` (`usage`, `total_cost_usd`)                                                                                                    |
| `zcode`              | **не поддерживается** — модель/effort задаются в ZCode (`/model`, `/effort`) | лог сессии (`turn.started → modelSelection`)                                                                                                                 |
| `opencode`           | `provider/model`; без флага — модель из конфига opencode                     | `opencode session export` → `<workspace>/.hmb-export.json` (итог сессии, cost, ttft, длительность); сессия сохраняется архивной с заголовком `hmb <task-id>` |

### 4.3 run_batch — серия «задачи × модели»

```
python -m hmb_runner run_batch --tasks <id…> | --suite <имя из suites/>   # одно из
                               --models <provider/model…>
                               [--repeat N] [--timeout-min N] [--notes "…"]
                               [--audit] [--max-cost-usd X] [--no-record] [--dry-run]
python -m hmb_runner run_batch --spec <файл.yaml | имя из suites/>        # то же в yaml
python -m hmb_runner run_batch --resume results/batch-<таймстемп>          # докрутить серию
```

UPD 2026-12-26: ВАЖНО: для батч-режима очень полезно/критично узнавать число израсходованных токенов/денег/кредитов
после каждой итерации. Вопрос: можно ли чисто время измерять?

`--agent claude|zcode|opencode` (по умолчанию opencode; CLI-флаг приоритетнее
поля `agent:` в spec). Расход учитывается сам — из лога сессии самой ячейки,
без чекпоинтов. Ячейка = полный `run_cli` в тихом режиме (без шапки и пауз);
серия печатает по строке на ячейку: `[i/n] task × model → PASS score=… |
время | токены | $ | FAIL-проверки`. Порядок — round-robin по моделям внутри
каждой (repeat, задача), чтобы дрейф условий машины бил по всем моделям
одинаково. Ошибка одной ячейки серию не останавливает. Audit по умолчанию
выключен (см. 4.4).

Откуда токены/стоимость — та же механика, что у одиночного `run_cli`
того же агента (таблица источников — 4.2):

| агент      | `--models` / `models:`                              | токены / стоимость в state.jsonl                                              |
| ---------- | --------------------------------------------------- | ----------------------------------------------------------------------------- |
| `opencode` | `provider/model`, несколько — round-robin           | session export: итог сессии + cost (у free-моделей `cost = 0`)                |
| `claude`   | имена моделей claude, напр. `glm-5.3-flash[1m]`     | result-событие: `usage` + `total_cost_usd`; факт-модель/разбивка — `modelUsage` |
| `zcode`    | **не задаются** — модель одна, из конфига ZCode     | result-событие: токены есть, `cost` zcode не отдаёт — в сводках прочерк       |

**Подводный камень (claude → GLM): `cost_usd` условный.** `total_cost_usd`
считается CLI по прайсу Anthropic (Opus), а не по кредитам z.ai — для
GLM-моделей это **условная** величина: в state/сводки пишется как есть,
но деньгами GLM-ячеек не измеряется (сравнивай по токенам/времени/score).
На аварийный стоп `--max-cost-usd` влияет так же условно (см. §7).

**`--agent zcode`: модель одна, задаётся в ZCode.** У headless `zcode -p`
нет флага `--model`: модель (и effort) фиксируется в конфиге
`~/.zcode/v2/provider_config.json` (`defaultModelSelection`, задаётся в
ZCode командой `/model`). Поэтому:

- `--models` / `models:` при `--agent zcode` — **ошибка запуска** (fail fast);
- матрица = задачи × [модель из конфига] × repeat; заявленная (`model`) —
  конфиг на момент старта, факт-модель (`model_actual`) — из лога сессии
  (`turn.started → modelSelection`);
- сравнение моделей на zcode = **отдельные батчи**: серия → `/model` в
  ZCode → следующая серия (сводки у каждой свои);
- конфиг без `defaultModelSelection` → отказ до старта серии (fail fast) —
  headless-прогонам не на чем работать.

**Откуда берутся задачи.** `--tasks` — явный список id (все id — `list`);
`--suite <имя>` — файл `suites/<имя>.yaml`, список в поле `tasks` (то же
поле работает и в spec-файле серии). Штатный набор **`core`** — это
[suites/core.yaml](suites/core.yaml), три задачи v0, по одной на категорию:

```
code-001-json-flatten   term-001-log-report   xls-001-sales-pivot
```

Свой набор — такой же yaml в `suites/` (имя файла = имя suite) или поле
`tasks` в spec-файле. Приоритет: `--tasks` > `--suite` > `tasks:` в spec >
`suite:` в spec.

Spec-файл (CLI-флаги приоритетнее полей) — готовый пример с комментариями:
[suites/batch-example.yaml](suites/batch-example.yaml); предпросмотр матрицы
без запуска — `python -m hmb_runner run_batch --spec batch-example --dry-run`.

```yaml
agent: opencode          # или claude / zcode (детали выше)
tasks: [xls-002-sentiment, code-002-chart-draw-tools-v2]   # или suite: core
models: [opencode/glm-5, opencode/deepseek-v4.1-flash-free]
repeat: 3
timeout_min: 20          # иначе time_limit_min каждой задачи
max_cost_usd: 5.0        # мягкий стоп по накопленной стоимости
audit: false
```

Каталог серии `results/batch-<таймстемп>/`:

| файл            | содержимое                                                                                                             |
| --------------- | ---------------------------------------------------------------------------------------------------------------------- |
| `batch.yaml`    | нормализованная спецификация + порядок ячеек (по нему работает `--resume`)                                             |
| `state.jsonl`   | строка на завершённую ячейку: статус `ok / timed_out / error`, score, checks, verifier_tail, токены, cost, факт-модель |
| `summary.jsonl` | агрегаты task × model: медианы score/времени/шагов, pass@1, суммы токенов и стоимости                                  |
| `summary.xlsx`  | листы «Матрица» (блоки метрик: строки-задачи × колонки-модели), «Прогоны» (long-format), «Ошибки», «Аудит»             |
| `audit.jsonl`   | появляется после `audit_batch`                                                                                         |

`--resume` перечитывает `batch.yaml` + `state.jsonl` и выполняет только
недостающие ячейки — безопасно после краха, Ctrl+C или бюджетного стопа.
`--max-cost-usd`: у моделей с `cost = 0` (free) не срабатывает.

Коды выхода: `0` — все ячейки завершились (FAIL по score — тоже измерение),
`1` — есть ошибки ячеек, `2` — стоп по бюджету, `130` — прервано оператором.

### 4.4 audit_batch — аудит готовой серии

```
python -m hmb_runner audit_batch results/batch-<таймстемп> --agent opencode|claude|zcode [--model <model>]
                               [--only-fail] [--limit N] [--include-broken] [--fresh] [--timeout-min N]
```

Харнес и модель аудитора выбираете вы — они могут отличаться от измеряемых
(промпт аудита обезличен). По умолчанию берутся ячейки со статусом `ok`;
`--only-fail` — только FAIL, `--include-broken` — добавить timed_out/error,
`--limit N` — не более N аудитов. Ячейки, где аудит уже был (в workspace есть
`<таймстемп>_audit/`), пропускаются; `--fresh` — повторить.

Расход аудитора пишется **отдельно** от измеряемых ячеек — в `audit.jsonl` и
лист «Аудит» сводки. Для claude/zcode-аудитора — один чекпоинт расхода на весь
проход.

### 4.5 verify — проверка и запись

```
python -m hmb_runner verify <task-id> [--workspace <dir>] [--notes "…"] [--model <model>] [--no-record]
```

Запускает verifier, пишет строку в журнал, формирует отчёт и трассу.
Режим прогона (`manual`/`cli`), агент, модель и версии берутся из
`<workspace>/.hmb-run.json`. Повторный `verify` (например, после правки
verifier'а по итогам аудита) дописывает **новую** строку — старые не трогаются.

## 5. Audit (что делает)

Аудитор — LLM в headless-сеансе, режим «только чтение»: инструменты записи и
shell отобраны, править код он не может, только предлагает правки. Ему
отдаются все скрытые материалы задачи (это допустимо — оценка уже выставлена):
`task.yaml` с полной рубрикой, код `verify/`, вывод проверки, трасса решения.
Вердикт — «справедливо / несправедливо» с обоснованием — сохраняется в
`<workspace>/<таймстемп>_audit/audit.md`. Оценку аудит не меняет: при
«несправедливо» дорабатываете verifier и перезапускаете `verify --workspace`.
Повторные аудиты (как и verify) не затирают прежние — у каждого свой таймстемп.

## 6. Артефакты

В workspace прогона:

| файл                            | что внутри                                                                                |
| ------------------------------- | ----------------------------------------------------------------------------------------- |
| `.hmb-run.json`                 | метаданные: задача, агент, модель, версии, время старта, `hmb_sec`                        |
| `_prompt.txt`                   | промпт, отданный агенту                                                                   |
| `.hmb-session.jsonl`            | полный лог сессии агента (stream-json)                                                    |
| `.hmb-export.json`              | opencode: факт-модель, итоговые токены, cost, ttft, тайминги, разбивка по моделям         |
| `<таймстемп>_verifier_reports/` | трасса решения `trace.md` / `trace.html` (строится на verify, вне времени прогона)        |
| `<таймстемп>_audit/`            | материалы аудита и `audit.md`; лог сессии аудитора — `.hmb-audit-<таймстемп>.jsonl` рядом |

В `results/`:

| файл                                | что внутри                                                                                       |
| ----------------------------------- | ------------------------------------------------------------------------------------------------ |
| `journal.xlsx`                      | общий журнал, лист «Журнал», одна строка на прогон                                               |
| `report-<таймстемп>-<task-id>.xlsx` | отчёт прогона: «Статистика», «Ошибки» (проваленные проверки), «Кейсы» (детали из `$HMB_DETAILS`) |
| `journal-DRAFT-<таймстемп>.xlsx`    | результат, если журнал был заблокирован во время прогона — строку перенести в журнал вручную     |
| `batch-<таймстемп>/`                | файлы серии, см. 4.3                                                                             |

Колонки журнала, которые пишет код: `ts_utc, mode, task_id, category, scoring,
score, passed, hmb_sec, model` (факт), `model_requested, agent, extension,
vscode, cli, python, notes, host, workspace, verifier_suspect, num_turns,
agent_sec, api_sec, ttft_ms, inference_geo, speed, cost_usd, terminal_reason,
session_id, tokens_in, tokens_out, tokens_reasoning, tokens_cache_read,
tokens_cache_write`. Значения раскладываются **по заголовкам**, поэтому
колонки можно переставлять и добавлять свои — ручные колонки оператора код не
трогает.

## 7. Подводные камни

- **Журнал открыт в Excel** → откажут только команды, которые пишут в журнал
  (`verify`, `run_cli`, `run_batch` без `--no-record`). `list`, `snapshot`,
  `sanity`, `run_manual`, `audit_batch`, `--dry-run` и `--no-record` работают.
  Заблокирован прямо во время прогона → результат уйдёт в `journal-DRAFT-*.xlsx`.
- **Журнал только дописывается.** Исправить оценку = новый `verify`, новая строка.
- **Два старта в одну секунду** дают одинаковые имена workspace — runner
  откажет; повторите команду (или `--force`, если старый не нужен).
- **Чекпоинт расхода** (`run_manual`, `run_cli`, audit) — только если stdin
  интерактивен; в скриптах пропускается.
- **`run_batch`** — free-модели opencode имеют `cost = 0`, лимит
  `--max-cost-usd` на них не действует; у zcode `cost` нет вовсе (прочерк),
  а `cost_usd` claude на GLM — условный (CLI считает по прайсу Opus, не по
  кредитам z.ai) — на стоп он влияет как условная величина. Сравнение
  агентов деньгами между харнесами не корректно — только score/время/токены.
- **`run_batch --agent zcode`** — модель одна (конфиг ZCode, `/model`);
  `--models` отвергается; смена моделей = отдельные батчи (см. 4.3).
- **opencode-сессии прогонов** архивируются (`--archived`) — в списке сессий
  opencode их нет, но `opencode session export <id>` работает.

## 8. Структура

- `tasks/<category>/<task-id>/` — `task.yaml` (промпт, настройки), `env/`
  (стартовый workspace), `verify/` (печатает `SCORE: <доля>`; детальные кейсы
  — jsonl-строками в `$HMB_DETAILS`), `solution/` (эталон для `sanity`),
  `tools/` (генераторы данных с фиксированным сидом)
- `hmb_runner/` — CLI: `list / run_manual / run_cli / run_batch / audit_batch / verify / sanity / snapshot`
- `suites/` — наборы задач и spec-файлы серий:
  - `core.yaml` — набор **core**: `code-001-json-flatten`, `term-001-log-report`,
    `xls-001-sales-pivot` (v0, по одной задаче на категорию)
  - `batch-example.yaml` — пример spec серии; копировать под своё имя
- `results/` (в репе), `../y2026-hmb-workspaces/` (рядом с репой) — журнал и
  рабочие папки (в git не входят)
