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

def generate_oe_campaign(chat_id: int, start_date_str: str, week1_start: str, week1_seq: list,
                          week2_start: str, week2_seq: list, db,
                          admin_notify: str = '30,15,5', player_notify: str = '15,0'):
    """
    Генерирует расписание ОЭ на 21 день вперед и записывает в БД.
    admin_notify — минуты до старта для DM админам (CSV).
    player_notify — минуты до старта для автопоста в группу (CSV, пусто = не уведомлять).
    """
    db.clear_oe_tasks(chat_id)
    start_date = datetime.strptime(start_date_str, "%d.%m.%Y")

    for day in range(21):
        current_date = start_date + timedelta(days=day)
        date_str = current_date.strftime("%d.%m.%Y")
        week_num = (day // 7) + 1 # 1, 2, 3
        day_num = day + 1 # 1 to 21

        # Дни 1-6 (Пн-Сб) - первый шаблон
        if day < 6:
            tasks = calc_schedule(week1_start, week1_seq)
        # С 7-го дня (Вс) и далее - второй шаблон
        else:
            tasks = calc_schedule(week2_start, week2_seq)

        for t in tasks:
            db.add_oe_task(
                chat_id=chat_id,
                name=t['name'],
                task_date=date_str,
                start_time=t['start_time'],
                end_time=t['end_time'],
                week_num=week_num,
                day_num=day_num,
                admin_notify=admin_notify,
                player_notify=player_notify,
            )
