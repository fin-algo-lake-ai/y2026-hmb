"""Пересоздаёт env/data/orders.xlsx детерминированно (фиксированный сид).

Аналог xls-002-sentiment1, но вместо колонки "product" — колонка
"product_description" с фиксированными описаниями товаров по ~31000
символов. Уникальных текстов всего 4 (по одному на продукт: widget-a,
widget-b, gadget-c, gadget-d), каждый начинается с названия продукта.
Тексты детерминированно собираются из пула абзацев (rng, сидированный
строкой "<SEED>-<product>" — стабилен между запусками), поэтому содержимое
воспроизводимо.

Дедупликация (ключевое требование масштабируемости):
- feedback — конечный словарь шаблонов (тот же лексикон, что в verifier
  и solve);
- product_description — 4 повторяющихся текста, xlsx хранит их в
  sharedStrings один раз, поэтому файл остаётся маленьким, хотя суммарно
  в колонке ~3.1M символов (~800k токенов).

Запуск из каталога задачи:  python tools/gen_orders.py [--rows N] [--force]

Без --force перезапись существующего env-файла запрещена (ручной файл
не будет перезаписан случайно).
"""
import argparse
import random
from pathlib import Path

from openpyxl import Workbook

SEED = 20261129
N_DEFAULT = 100
TARGET_DESC_CHARS = 31_000
REGIONS = ["east", "north", "south", "west"]
PRODUCTS = [("widget-a", 9.5), ("widget-b", 14.5),
            ("gadget-c", 39.0), ("gadget-d", 4.2)]

PHRASES = {
    "positive": ["All is good", "Great service", "Fast delivery, thanks",
                 "Product works perfectly", "Very satisfied",
                 "Excellent quality", "Will order again"],
    "negative": ["All is bad", "Terrible support", "Item arrived broken",
                 "Too expensive for this quality", "Very disappointed",
                 "Slow shipping", "Would not recommend"],
    "neutral": ["Where is my invoice", "Please confirm delivery date",
                "Do you have this in black", "How to return the item",
                "Tracking number not received", "Is warranty included"],
}

# Распределение классов ~45/35/20 процентов.
WEIGHTS = (0.45, 0.35, 0.20)

# Пул абзацев для описаний товаров ({name} подставляется при сборке).
PARAGRAPHS = [
    "The {name} is a compact general-purpose device designed for daily use "
    "in home and office environments. The enclosure is made of impact-"
    "resistant ABS plastic with a matte finish that resists fingerprints "
    "and minor scratches. All external surfaces are rounded, and the rubber "
    "feet on the bottom keep the unit stable on desks, shelves and other "
    "flat surfaces.",

    "Each {name} unit is assembled on a single printed circuit board with "
    "surface-mounted components. The board is coated with a conformal "
    "lacquer that protects the electronics from humidity and dust. The "
    "internal layout leaves free space around the main controller, which "
    "improves cooling and simplifies factory servicing.",

    "The power subsystem of the {name} accepts input voltage in the range "
    "of 100 to 240 volts at 50 or 60 hertz. An internal fuse protects the "
    "circuitry from short circuits, and a varistor suppresses short voltage "
    "surges in the mains. Power consumption in active mode does not exceed "
    "the value stated on the rating label of the unit.",

    "The front panel of the {name} carries a status indicator that changes "
    "color depending on the operating mode. A short single blink means the "
    "device is idle, a double blink means an operation is in progress, and "
    "a steady red light signals a fault that requires attention. The "
    "indicator is dimmed at night so it does not disturb users.",

    "Setup of the {name} takes only a few minutes. Unpack the unit, place "
    "it on a flat surface, connect the power cable and press the power "
    "button located on the right side of the enclosure. The device performs "
    "a short self-test and is ready for operation within ten seconds after "
    "power-on.",

    "The {name} supports operation in a wide temperature range, from five "
    "to thirty-five degrees Celsius, at relative humidity of up to eighty "
    "percent without condensation. Do not install the unit near heaters, "
    "in direct sunlight or in places where water can drip onto the "
    "enclosure. Keep at least ten centimeters of free space around the "
    "device for ventilation.",

    "For cleaning the {name}, disconnect the power cable and wipe the "
    "enclosure with a soft, slightly damp cloth. Do not use solvents, "
    "abrasive powders or alcohol-based solutions, as they can damage the "
    "surface finish. Never allow moisture to enter the ventilation slots "
    "or the connector openings.",

    "The {name} is delivered in a cardboard box with molded pulp inserts "
    "that hold the unit and its accessories in place during transport. The "
    "package includes the device itself, a power cable, a quick start "
    "guide and a warranty card. All packaging materials are recyclable and "
    "can be disposed of with paper waste.",

    "Quality control of the {name} is performed at several stages of "
    "production. Incoming components are sampled and tested, each assembled "
    "board passes an automated functional test, and every finished unit "
    "undergoes a burn-in run before packing. The serial number on the "
    "bottom label allows the manufacturer to trace the full production "
    "history of the unit.",

    "The firmware of the {name} is stored in flash memory and can be "
    "updated by the service center when improvements become available. "
    "During an update the status indicator blinks in a special pattern; "
    "do not disconnect the power cable until the update is finished and "
    "the indicator returns to the normal idle pattern.",

    "The {name} is designed for long service life with minimal "
    "maintenance. There are no user-serviceable parts inside the "
    "enclosure. If the unit does not power on, first check the wall "
    "outlet and the power cable connection, then press the power button "
    "again. If the problem persists, contact an authorized service "
    "center.",

    "Electromagnetic compatibility of the {name} was verified in an "
    "accredited laboratory. The device does not interfere with typical "
    "household radio equipment when installed and used according to this "
    "description, and it withstands electrostatic discharge events of the "
    "severity level declared for consumer electronics.",

    "The mechanical design of the {name} withstands accidental drops from "
    "a table height onto a hard floor when packed in its original "
    "transport box. The enclosure panels are joined with screws from the "
    "bottom, so no glue or clips are used, and the unit can be opened "
    "with a standard screwdriver by service personnel.",

    "Storage recommendations for the {name}: keep the unit in a dry room "
    "at a temperature from minus ten to plus forty degrees Celsius. Before "
    "long-term storage, disconnect the power cable and put the unit back "
    "into its original box. After storage in a cold room, let the device "
    "warm up to room temperature for two hours before power-on.",

    "The interface connectors of the {name} are gold-plated to resist "
    "oxidation and guarantee a reliable contact over thousands of "
    "connection cycles. Cables should be inserted fully and gently; do "
    "not use force and do not pull on the cable itself when "
    "disconnecting — always hold the connector body.",

    "Typical use cases for the {name} include small workshops, retail "
    "counters, classrooms and home offices. The device works equally well "
    "as a standalone unit and as part of a larger installation, and its "
    "compact dimensions allow several units to be placed side by side on "
    "a single shelf.",

    "The acoustic profile of the {name} is optimized for quiet "
    "environments. The cooling system uses a low-speed fan with a "
    "fluid-dynamic bearing, and the airflow path is lined with damping "
    "material. Under normal load the noise level stays below the value "
    "declared in the technical specification.",

    "Spare parts for the {name} are available through the authorized "
    "service network for at least five years after the end of production. "
    "When contacting support, always provide the serial number of the "
    "unit and a short description of the issue; this speeds up diagnosis "
    "and helps the service team prepare the right parts in advance.",

    "The {name} complies with the general safety requirements for "
    "information technology equipment. The power switch is rated for ten "
    "thousand switching cycles, the enclosure material is self-"
    "extinguishing, and internal wiring is secured with additional "
    "fasteners to prevent contact loosening during transport.",

    "Recycling of the {name} at the end of its service life should be "
    "performed in accordance with local regulations on electronic waste. "
    "Do not dispose of the unit with household garbage. The packaging "
    "marking on the box indicates that the device must be handed over to "
    "a designated collection point.",
]

TITLE = "{name} — Product Description and Technical Specification"
SECTIONS = ["General Information", "Design and Construction", "Electrical",
            "Installation", "Operating Conditions", "Care and Maintenance",
            "Packaging", "Quality Control", "Firmware", "Troubleshooting",
            "Compliance", "Storage and Transport", "Interfaces",
            "Typical Use", "Acoustics", "Service and Spare Parts",
            "Safety", "Recycling"]


def build_description(name):
    """Собирает текст описания длиной >= TARGET_DESC_CHARS.

    Детерминировано: rng сидируется строкой "<SEED>-<product>", поэтому
    текст не меняется между запусками генератора.
    """
    rng = random.Random(f"{SEED}-{name}")
    parts = [TITLE.format(name=name)]
    sec_no = 0
    while sum(len(p) for p in parts) < TARGET_DESC_CHARS:
        pool = PARAGRAPHS[:]
        rng.shuffle(pool)
        for para in pool:
            if sum(len(p) for p in parts) >= TARGET_DESC_CHARS:
                break
            sec = SECTIONS[sec_no % len(SECTIONS)]
            parts += ["", f"{sec_no + 1}. {sec}", para.format(name=name)]
            sec_no += 1
    return "\n".join(parts).strip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows", type=int, default=N_DEFAULT)
    ap.add_argument("--force", action="store_true",
                    help="разрешить перезапись существующего env-файла")
    args = ap.parse_args()

    out = (Path(__file__).resolve().parents[1] / "env" / "data"
           / "orders.xlsx")
    if out.exists() and not args.force:
        print(f"REFUSED: {out} уже существует; для перезапуска добавь "
              f"--force (файл ручной, случайная перезапись запрещена)")
        return

    descriptions = [build_description(name) for name, _ in PRODUCTS]
    for (name, _), d in zip(PRODUCTS, descriptions):
        assert d.startswith(name), f"описание {name} должно начинаться с названия"
        print(f"description[{name}]: {len(d)} chars")

    rng = random.Random(SEED)
    wb = Workbook()
    ws = wb.active
    ws.title = "Orders"
    ws.append(["date", "region", "product_description", "units",
               "unit_price", "feedback"])
    for _ in range(args.rows):
        month = rng.choice([7, 8, 9])
        day = rng.randint(1, 28)
        region = rng.choice(REGIONS)
        _, price = rng.choice(PRODUCTS)
        desc = rng.choice(descriptions)
        i = rng.random()
        if i < WEIGHTS[0]:
            cls = "positive"
        elif i < WEIGHTS[0] + WEIGHTS[1]:
            cls = "negative"
        else:
            cls = "neutral"
        feedback = rng.choice(PHRASES[cls])
        ws.append([f"2026-{month:02d}-{day:02d}", region, desc,
                   rng.randint(1, 50), price, feedback])
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)
    total = args.rows * sum(len(d) for d in descriptions) // len(descriptions)
    print(f"wrote {out} ({args.rows} rows, seed {SEED}, "
          f"~{total} chars in product_description)")


if __name__ == "__main__":
    main()
