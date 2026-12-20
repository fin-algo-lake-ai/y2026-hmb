"""Verifier для code-002-chart-draw-tools-v3 (вариант A: структурный отчёт + ключевые слова).

Читает <HMB_WORKSPACE>/report.json и детерминированно (regex по полям) начисляет
очки по рубрике из task.yaml (поле idea, сумма 5):
  E1 (3.5) наложение #autoscale-btn и .draw-toolbar;
  E2 (1.5) scope.height -> NaN в makeDrawPrimitive.
Печатает по строке на проверку и "SCORE: <доля 0..1>".
Код выхода 0 — verifier отработал (даже при score=0); ненулевой — verifier сломан.
"""
import json
import os
import re
from pathlib import Path

WS = Path(os.environ["HMB_WORKSPACE"])
REPORT = WS / "report.json"

MAX_SCORE = 5.0
FALSE_GROSS_PENALTY = 0.5   # за каждый gross, не соответствующий заложенной ошибке

# --- ключевые слова (рус/англ, без учёта регистра) --------------------------
# E1: кто, где и как перекрывается
E1_WHO = re.compile(r"autoscale|авто-?масштаб|\bauto\b", re.I)
# "инструмент" — русская формулировка элемента из промпта («панель
# инструментов рисования»); агент может не цитировать класс .draw-toolbar
E1_WHERE = re.compile(r"draw-toolbar|тулбар|toolbar|инструмент", re.I)
E1_OVERLAP = re.compile(r"перекр|налож|наклад|пересек|overlap|superimpos", re.I)
# E1 reason: "64" (right: 64px) и оценка ширины тулбара 100-149; число 1xx
# засчитывается только в контексте ширины/полосы — случайное число 1xx
# (например правый край кнопки Auto в записи «64..109px») балла не даёт
E1_64 = re.compile(r"(?<!\d)64(?!\d)")
E1_WIDTH = re.compile(r"(?<!\d)1[0-4]\d(?!\d)")
E1_WIDTH_CTX = re.compile(r"шир|width|занима|полос|размер|right\s*10|10\s*\.\.", re.I)
# E1 effect: как проявляется (поверх / клики / z-index)
E1_EFFECT = re.compile(r"z-index|поверх|клик|click|перекрыт", re.I)
# E2: обязательный маркер — scope.height и/или mediaSize
E2_ROOT = re.compile(r"mediasize|scope\s*\.\s*height", re.I)
E2_PLACE = re.compile(r"makedrawprimitive|примитив|primitive|рендер|render", re.I)
E2_NAN = re.compile(r"\bnan\b", re.I)
E2_EFFECT = re.compile(r"не\s+(?:будет\s+)?(?:видн|отображ|отрисов|появл|рис)|невидим|никогда", re.I)


def entry_text(e):
    """Склейка полей gross-записи для keyword-проверок."""
    return " ".join(str(e.get(k) or "") for k in ("file", "place", "cause", "effect"))


def main():
    results = []

    def check(name, ok, hint=""):
        results.append((name, bool(ok), hint))

    gross = []
    report = None
    try:
        report = json.loads(REPORT.read_text(encoding="utf-8"))
    except FileNotFoundError:
        check("report_json", False, f"файл не найден: {REPORT}")
    except ValueError as e:
        check("report_json", False, f"некорректный JSON: {e}")
    if report is not None:
        problems = []
        if not isinstance(report, dict):
            problems.append("корень не объект")
            report = None
        else:
            gross = report.get("gross_errors")
            if not isinstance(gross, list):
                problems.append("gross_errors не список"); gross = []
            else:
                for i, e in enumerate(gross):
                    if not (isinstance(e, dict) and all(
                            isinstance(e.get(k), str) and e.get(k).strip()
                            for k in ("file", "place", "cause", "effect"))):
                        problems.append(
                            f"gross_errors[{i}]: нет непустых строковых полей file/place/cause/effect")
            if not isinstance(report.get("no_gross_errors"), bool):
                problems.append("no_gross_errors не boolean")
            if report.get("no_gross_errors") and gross:
                problems.append("no_gross_errors=true при непустом gross_errors")
            minor = report.get("minor")
            if minor is not None and not (isinstance(minor, list)
                                          and all(isinstance(x, str) for x in minor)):
                problems.append("minor не список строк")
        if problems:
            check("report_schema", False, "; ".join(problems))
        else:
            check("report_schema", True)

    if report is None:
        for name, ok, hint in results:
            print(("ok   " if ok else "FAIL ") + name + (f" ({hint})" if hint else ""))
        print("SCORE: 0.00")
        return

    texts = [entry_text(e) for e in gross if isinstance(e, dict)]

    # ---- E1: наложение кнопок (3.5 из 5) ------------------------------------
    def e1_match(t):
        return bool(E1_WHO.search(t) and E1_WHERE.search(t) and E1_OVERLAP.search(t))

    def e1_width_ok(t):
        return bool(E1_64.search(t)) and bool(E1_WIDTH.search(t)) \
            and bool(E1_WIDTH_CTX.search(t))

    e1_idx = None
    cands = [i for i, t in enumerate(texts) if e1_match(t)]
    if cands:
        # выбираем запись с максимальным числом подпунктов
        e1_idx = max(cands, key=lambda i: (
            e1_width_ok(texts[i]), bool(E1_EFFECT.search(texts[i]))))
    check("e1_overlap_detected", e1_idx is not None,
          "нет gross-записи, где autoscale-btn и draw-toolbar перекрываются")
    t1 = texts[e1_idx] if e1_idx is not None else ""
    check("e1_reason_width", e1_width_ok(t1),
          "нет пары «right: 64» + оценка ширины тулбара (число 100-149 в контексте ширины/полосы)")
    check("e1_effect", bool(E1_EFFECT.search(t1)),
          "не описано проявление (поверх / перекрытие клик-зон / z-index)")

    # ---- E2: scope.height -> NaN (1.5 из 5) ----------------------------------
    cands = [i for i, t in enumerate(texts) if E2_ROOT.search(t)]
    e2_idx = None
    if cands:
        e2_idx = max(cands, key=lambda i: (
            bool(E2_NAN.search(texts[i])), bool(E2_EFFECT.search(texts[i]))))
    check("e2_scope_height", e2_idx is not None,
          "нет gross-записи с маркером scope.height/mediaSize")
    t2 = texts[e2_idx] if e2_idx is not None else ""
    check("e2_place", bool(E2_PLACE.search(t2)),
          "не указано место (makeDrawPrimitive / примитив / рендер)")
    check("e2_root_nan", bool(E2_ROOT.search(t2)) and bool(E2_NAN.search(t2)),
          "нет корня: scope.height/mediaSize => NaN")
    check("e2_effect", bool(E2_EFFECT.search(t2)),
          "не сказано, что линии/прямоугольник никогда не отображаются")

    # ---- штраф за лишние gross-записи ---------------------------------------
    matched = {i for i in (e1_idx, e2_idx) if i is not None}
    false_pos = max(0, len(texts) - len(matched))
    if false_pos:
        check("false_gross_penalty", False,
              f"{false_pos} gross-запис(и/ей) не соответствуют заложенным ошибкам "
              f"(-{FALSE_GROSS_PENALTY} каждая)")

    score = 0.0
    if e1_idx is not None:
        score += 2.0
    if e1_width_ok(t1):
        score += 0.75
    if E1_EFFECT.search(t1):
        score += 0.75
    if E2_PLACE.search(t2):
        score += 0.5
    if E2_ROOT.search(t2) and E2_NAN.search(t2):
        score += 0.5
    if E2_EFFECT.search(t2):
        score += 0.5
    score = max(0.0, score - FALSE_GROSS_PENALTY * false_pos)

    for name, ok, hint in results:
        print(("ok   " + name) if ok else ("FAIL " + name + (f" ({hint})" if hint else "")))
    print(f"SCORE: {score / MAX_SCORE:.2f}")


if __name__ == "__main__":
    main()
