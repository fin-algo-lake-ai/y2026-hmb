Формат: заголовок 2-го уровня (если сделано - опционально зачёркиваем двойными тильдами), ниже блок details


# Часть 1. Беклог

## Batch mode: матрица задач × моделей одним запуском (opencode)
<details>
2026-12-17: Дизайн проработан: <a href="docs/batch-mode-design.md">docs/batch-mode-design.md</a>.
Ключевое: токены/стоимость/факт-модель берутся из `opencode session export` — паузы
фиксации расхода (usage_checkpoint) в батче не нужны; `run_batch` = цикл по матрице
task × model × repeat (round-robin по моделям), state.jsonl + resume, сводная
матрица в summary.xlsx. Заодно чинит метрики одиночного run_cli opencode
(сейчас токены = последний шаг, модель не факт). Решения оператора: audit в
батче выключен, отдельный проход <code>audit_batch</code> по батчу с выбором
харнеса/модели аудитора; колонки agent/model_requested/tokens_* утверждены и
<b>добавлены в код</b>; сабагентов opencode логировать детально (§5.1).
Порядок: export-метрики → ядро run_batch → summary → resume/бюджет/audit_batch.
Реализация: колонки журнала + <b>шаг 1 сделан</b> (2026-12-17): факт-модель,
итоговые токены сессии, стоимость, ttft_ms, duration (busy→idle), outcome и
tokens_by_model — из <code>opencode session export</code> (артефакт
.hmb-export.json в workspace); --title/--archived у opencode-сессий (export
архивной сессии проверен); колонка cli = версия фактического агента; колонка
model_requested; чекпоинт расхода больше не падает при закрытом stdin.
<b>Шаг 2 сделан</b> (2026-12-17): ядро <code>run_batch</code> — матрица
task × model × repeat (round-robin по моделям), spec/suite/флаги, тихий режим
run_cli_task/verify_task, state.jsonl (status ok/timed_out/error — сбой агента
виден как ОШИБКА АГЕНТА), --resume, --max-cost-usd, --dry-run, коды выхода
0/1/2/130. Контрольный мини-батч 1×2×1 на free-моделях — ok.
<b>Шаги 3–4 сделаны</b> (2026-12-17): summary.jsonl + summary.xlsx (листы
«Матрица» блоками метрик task×model, «Прогоны» long-format, «Ошибки»,
«Аудит»; пересобирается при resume/audit_batch) и <code>audit_batch</code>
(выбор ячеек status=ok, --only-fail/--limit/--fresh/--include-broken, чекпоинт
расхода один на проход для не-opencode аудитора, вердикт парсится из
audit.md, расход аудитора в audit.jsonl отдельно от измеряемых ячеек,
+ лист «Аудит» в сводке). Осталось: контрольный прогон на реальной матрице.
</details>


# Часть 2. Сделано

## ~~Batch mode: агенты claude и zcode в run_batch~~
<details>
2026-12-26: Суть: batch был жёстко привязан к opencode («только opencode» в
README §4.3 и docs/batch-mode-design.md §3).<br>
2026-12-26: Сделано: <code>run_batch --agent claude|zcode|opencode</code> и
поле <code>agent:</code> в spec (CLI-флаг приоритетнее). claude: --models —
имена моделей claude, round-robin; токены/cost — из result-события
(+ факт-модель и tokens_by_model из modelUsage); cost = total_cost_usd у
GLM условный (прайс Opus, не кредиты z.ai) — оговорка в README §4.3/§7 и
§3/§12 дизайна. zcode: --models/models: запрещены (у headless <code>zcode -p</code>
нет флага --model), матрица = задачи × модель из конфига ZCode × repeat,
нет defaultModelSelection — fail fast до старта; смена моделей — отдельные
батчи с /model между ними. Сводки переносят отсутствие токенов/cost
прочерком (не нулём); WARNING серии называет механизм агента
(--dangerously-skip-permissions / yolo / --auto); --resume работает для
всех агентов (агент в batch.yaml). Проверено: sanity --all зелёный,
dry-run claude/zcode/opencode, живая claude-ячейка и opencode-ячейка.
</details>

## ~~Пример spec-файла серии + проверка журнала только для пишущих команд~~
<details>
2026-12-19: Суть: готового batch.yaml-примера в репе не было; проверка блокировки
журнала стояла до разбора команды — с журналом в Excel отказывали даже list/snapshot
и run_batch --dry-run.<br>
2026-12-19: Сделано: <code>suites/batch-example.yaml</code> (free-модели, проверен
--dry-run); check_journal_writable вызывается только для verify/run_cli/run_batch
без --no-record (dry-run тоже не требует журнала).
</details>

## ~~Время для воркспейса~~
<details>
2026-10-16: Суть: Генерировать воркспейс с таймстемпом в качестве префикса (точность до секунды).<br>
2026-10-17: Сделано: `start` создаёт `workspaces/<ГГГГММДДТЧЧММСС>-<task-id>`, `verify` без `--workspace` берёт самый свежий воркспейс задачи.
</details>

