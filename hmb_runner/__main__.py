"""CLI: python -m hmb_runner {list,run_manual,run_cli,run_batch,audit_batch,verify,sanity,snapshot}."""

import argparse
import sys

from hmb_runner import core


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    ap = argparse.ArgumentParser(prog="hmb",
                                 description="HMB runner v0 — прогон бенчмарка: "
                                             "вручную из VSCode (run_manual) "
                                             "или headless-CLI (run_cli)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="список задач")

    p = sub.add_parser("run_manual", aliases=["start"],
                       help="развернуть чистый workspace и напечатать "
                            "промпт для панели VSCode (бывш. `start`)")
    p.add_argument("task_id")
    p.add_argument("--force", action="store_true",
                   help="пересоздать workspace, даже если он уже есть")

    p = sub.add_parser("run_cli", help="автоматический прогон: headless-агент "
                                       "(`claude -p` / `zcode -p` / `opencode run`) "
                                       "+ verifier + журнал")
    p.add_argument("task_id")
    p.add_argument("--agent", choices=["claude", "zcode", "opencode"], default="claude",
                   help="headless-агент (по умолчанию claude; zcode — Z.ai GLM, "
                        "модель/effort фиксируются в самом ZCode, /model; "
                        "opencode — SST opencode, модель из --model или его конфига)")
    p.add_argument("--model", help="модель для агента (иначе модель по умолчанию CLI; "
                                   "для zcode не поддерживается)")
    p.add_argument("--notes", help="заметка к прогону")
    p.add_argument("--timeout-min", type=int,
                   help="лимит агента в минутах (иначе time_limit_min задачи)")
    p.add_argument("--force", action="store_true",
                   help="пересоздать workspace, даже если он уже есть")
    p.add_argument("--no-record", action="store_true", help="не писать в журнал")
    p.add_argument("--skip-audit", action="store_true",
                   help="не запускать этап audit (перепроверка вердикта verifier'а "
                        "той же LLM) после verify")

    p = sub.add_parser("run_batch", help="серия прогонов: матрица задачи × модели "
                                         "на opencode/claude/zcode "
                                         "(docs/batch-mode-design.md)")
    p.add_argument("--spec", help="yaml-спецификация батча (путь или имя из suites/)")
    p.add_argument("--suite", help="набор задач: имя из suites/ или путь")
    p.add_argument("--tasks", nargs="+", help="task-id'ы ячеек")
    p.add_argument("--models", nargs="+",
                   help="модели ячеек: provider/model (opencode) или имя модели "
                        "claude (round-robin по --models; для zcode не задаются — "
                        "модель из конфига ZCode)")
    p.add_argument("--repeat", type=int, help="прогонов на ячейку (по умолчанию 1)")
    p.add_argument("--timeout-min", type=int,
                   help="лимит ячейки в минутах (иначе time_limit_min задачи)")
    p.add_argument("--notes", help="заметка к прогонам")
    p.add_argument("--agent", choices=["claude", "zcode", "opencode"], default=None,
                   help="харнес ячеек (по умолчанию opencode; claude — модели как "
                        "в run_cli --model; zcode — модель одна, из конфига ZCode)")
    p.add_argument("--audit", action="store_true", default=None,
                   help="этап audit после verify каждой ячейки (по умолчанию выключен; "
                        "отдельный проход по батчу — audit_batch, в планах §8)")
    p.add_argument("--max-cost-usd", type=float,
                   help="аварийный стоп: суммарная стоимость серии (0/не задан — без лимита)")
    p.add_argument("--no-record", action="store_true", default=None,
                   help="не писать ячейки в журнал journal.xlsx")
    p.add_argument("--dry-run", action="store_true",
                   help="показать матрицу ячеек и выйти")
    p.add_argument("--resume", metavar="BATCH_DIR",
                   help="докрутить батч из results/batch-<ts>/ (перечитывает "
                        "batch.yaml + state.jsonl)")

    p = sub.add_parser("verify", help="проверить workspace и записать результат в журнал")
    p.add_argument("task_id")
    p.add_argument("--workspace", help="каталог workspace (по умолчанию самый свежий задачи)")
    p.add_argument("--notes", help="заметка к прогону")
    p.add_argument("--model", help="модель в панели, если известна")
    p.add_argument("--no-record", action="store_true", help="только проверить, не писать в журнал")

    p = sub.add_parser("audit_batch", help="отдельный проход аудита по завершённому "
                                           "батчу: харнес и модель аудитора задаёт "
                                           "оператор (docs/batch-mode-design.md §8)")
    p.add_argument("batch_dir", help="каталог батча results/batch-<таймстемп>/")
    p.add_argument("--agent", choices=["claude", "zcode", "opencode"], default="opencode",
                   help="харнес аудитора (по умолчанию opencode — расход учитывается "
                        "автоматически)")
    p.add_argument("--model", help="модель аудитора provider/model "
                                   "(для zcode не поддерживается)")
    p.add_argument("--only-fail", action="store_true",
                   help="аудировать только FAIL-ячейки")
    p.add_argument("--limit", type=int, help="не более N аудитов за проход")
    p.add_argument("--fresh", action="store_true",
                   help="повторить аудит, даже если в workspace уже есть <ts>_audit/")
    p.add_argument("--include-broken", action="store_true",
                   help="включить timed_out/error-ячейки")
    p.add_argument("--timeout-min", type=int,
                   help="лимит аудитора в минутах (по умолчанию 10)")

    p = sub.add_parser("sanity", help="verifier на эталонном решении (score должен быть 1.0)")
    p.add_argument("task_id", nargs="?")
    p.add_argument("--all", action="store_true", help="все задачи")

    sub.add_parser("snapshot", help="показать снимок versions")

    a = ap.parse_args()

    # журнал не должен быть открыт в Excel и т.п. — но проверка нужна только
    # командам, которые в него пишут; list/snapshot/sanity/run_manual/
    # audit_batch, а также --no-record и --dry-run работают с открытым журналом
    records = (a.cmd in ("verify", "run_cli", "run_batch")
               and not getattr(a, "no_record", False)
               and not (a.cmd == "run_batch" and a.dry_run and not a.resume))
    if records:
        core.check_journal_writable()

    if a.cmd == "list":
        core.list_tasks()
    elif a.cmd in ("run_manual", "start"):
        core.start_task(a.task_id, a.force)
    elif a.cmd == "run_cli":
        core.run_cli_task(a.task_id, model=a.model, notes=a.notes,
                          timeout_min=a.timeout_min, force=a.force,
                          record=not a.no_record, agent=a.agent,
                          skip_audit=a.skip_audit)
    elif a.cmd == "run_batch":
        sys.exit(core.run_batch(spec=a.spec, suite=a.suite, tasks=a.tasks,
                                models=a.models, repeat=a.repeat,
                                timeout_min=a.timeout_min, notes=a.notes,
                                agent=a.agent, audit=a.audit,
                                max_cost_usd=a.max_cost_usd,
                                record=not a.no_record,
                                dry_run=a.dry_run, resume=a.resume))
    elif a.cmd == "audit_batch":
        sys.exit(core.audit_batch(a.batch_dir, agent=a.agent, model=a.model,
                                  only_fail=a.only_fail, limit=a.limit,
                                  fresh=a.fresh, include_broken=a.include_broken,
                                  timeout_min=a.timeout_min))
    elif a.cmd == "verify":
        core.verify_task(a.task_id, a.workspace, a.notes, a.model,
                         record=not a.no_record)
    elif a.cmd == "sanity":
        if not a.all and not a.task_id:
            ap.error("укажи task_id или --all")
        ids = [c["id"] for c in core.all_tasks()] if a.all else [a.task_id]
        ok = all([core.sanity_task(i) for i in ids])
        sys.exit(0 if ok else 2)
    elif a.cmd == "snapshot":
        for k, v in core.snapshot_versions().items():
            print(f"{k:14} {v}")


if __name__ == "__main__":
    main()
