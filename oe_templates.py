"""
Шаблоны ОЭ (Осады/Эвентов) для Kingdom Guard.

Неделя 1: 7 заданий в день (Башни x2, Стражи x2, Титаны x2, Золото x1)
Недели 2-4: 9 заданий в день (Башни x2, Стражи x2, Титаны x2, ПВП x2, Золото x1)

Длительности:
  Башни, Стражи, Титаны, ПВП — 2ч 30мин (150 мин)
  Золото — 4ч (240 мин)
"""

from datetime import datetime, timedelta

# Типы заданий с длительностями в минутах
TASK_TYPES = {
    'Башни':   150,
    'Стражи':  150,
    'Титаны':  150,
    'ПВП':     150,
    'Золото':  240,
}

# Шаблон недели 1 — порядок заданий по умолчанию
WEEK1_DEFAULT = [
    'Башни', 'Башни', 'Стражи', 'Стражи', 'Титаны', 'Титаны', 'Золото'
]

# Шаблон недель 2-4 — порядок заданий по умолчанию
WEEK2_4_DEFAULT = [
    'Башни', 'Башни', 'Стражи', 'Стражи', 'Титаны', 'Титаны', 'ПВП', 'ПВП', 'Золото'
]

# Доступные типы заданий для выбора
ALL_TASK_TYPES = list(TASK_TYPES.keys())


def calc_schedule(start_time_str: str, task_order: list) -> list:
    """
    По времени начала первого задания и порядку заданий
    возвращает список (name, start_time, end_time).
    Поддерживает переход через полночь.
    """
    result = []
    current = datetime.strptime(start_time_str, '%H:%M')

    for task_name in task_order:
        duration = TASK_TYPES.get(task_name, 150)
        start_str = current.strftime('%H:%M')
        end_dt = current + timedelta(minutes=duration)
        end_str = end_dt.strftime('%H:%M')
        result.append({
            'name': task_name,
            'start_time': start_str,
            'end_time': end_str,
            'overnight': end_str < start_str or (end_dt.day > current.day),
        })
        current = end_dt

    return result


def format_schedule_preview(start_time: str, task_order: list, week_label: str) -> str:
    """Форматирует превью расписания для отправки в Telegram."""
    tasks = calc_schedule(start_time, task_order)
    text = f"📋 *{week_label}* — старт `{start_time}`:\n\n"
    for i, t in enumerate(tasks, 1):
        overnight_mark = " *(→ след. день)*" if t['overnight'] else ""
        text += f"{i}. *{t['name']}* `{t['start_time']}` — `{t['end_time']}`{overnight_mark}\n"
    return text


def parse_task_order(text: str, week: int) -> tuple:
    """
    Парсит строку с порядком заданий.
    Возвращает (task_order, error) или (None, error_msg).
    
    Формат: 'Башни Башни Стражи Стражи Титаны Титаны Золото'
    или короткий: 'Б Б С С Т Т З' (Б=Башни, С=Стражи, Т=Титаны, П=ПВП, З=Золото)
    """
    SHORT_MAP = {
        'б': 'Башни', 'с': 'Стражи', 'т': 'Титаны', 'п': 'ПВП', 'з': 'Золото',
        'баш': 'Башни', 'стр': 'Стражи', 'тит': 'Титаны', 'пвп': 'ПВП', 'зол': 'Золото',
    }

    expected = 7 if week == 1 else 9
    parts = text.strip().split()
    result = []

    for p in parts:
        p_lower = p.lower().rstrip('.')
        if p_lower in SHORT_MAP:
            result.append(SHORT_MAP[p_lower])
        elif p.capitalize() in TASK_TYPES:
            result.append(p.capitalize())
        elif p.lower() in [t.lower() for t in TASK_TYPES]:
            matched = next(t for t in TASK_TYPES if t.lower() == p.lower())
            result.append(matched)
        else:
            return None, f"Неизвестное задание: '{p}'. Доступные: {', '.join(TASK_TYPES.keys())}"

    if len(result) != expected:
        return None, (
            f"Нужно ровно {expected} заданий, получено {len(result)}.\n"
            f"Пример для {'недели 1' if week == 1 else 'недель 2-4'}:\n"
            f"`{' '.join(WEEK1_DEFAULT if week == 1 else WEEK2_4_DEFAULT)}`"
        )

    return result, None
