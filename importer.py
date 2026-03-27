"""
Парсер расписания из Excel (.xlsx) и CSV файлов.

Формат таблицы (первая строка — заголовок, игнорируется):
  Колонка 1: День недели  — пн/вт/ср/чт/пт/сб/вс или 0-6 или каждый
  Колонка 2: Название     — текст
  Колонка 3: Начало       — ЧЧ:ММ
  Колонка 4: Конец        — ЧЧ:ММ
  Колонка 5: Описание     — текст (необязательно)

Пример:
  пн | Утренний рейд    | 09:00 | 11:00 |
  вт | Сбор ресурсов    | 14:00 | 16:00 | Не забудьте инвентарь
  сб | Ночной турнир    | 22:30 | 02:30 | Через полночь!
  каждый | Дневной бонус | 12:00 | 13:00 |
"""

import io
import csv
from datetime import datetime
from typing import Union


DAY_MAP = {
    'пн': 0, 'вт': 1, 'ср': 2, 'чт': 3, 'пт': 4, 'сб': 5, 'вс': 6,
    'пон': 0, 'вто': 1, 'сре': 2, 'чет': 3, 'пят': 4, 'суб': 5, 'вос': 6,
    'понедельник': 0, 'вторник': 1, 'среда': 2, 'среду': 2,
    'четверг': 3, 'пятница': 4, 'пятницу': 4,
    'суббота': 5, 'субботу': 5, 'воскресенье': 6,
    'monday': 0, 'tuesday': 1, 'wednesday': 2, 'thursday': 3,
    'friday': 4, 'saturday': 5, 'sunday': 6,
    'mon': 0, 'tue': 1, 'wed': 2, 'thu': 3, 'fri': 4, 'sat': 5, 'sun': 6,
    '0': 0, '1': 1, '2': 2, '3': 3, '4': 4, '5': 5, '6': 6,
}

EVERY_DAY_ALIASES = {'каждый', 'каждый день', 'ежедневно', 'every', 'everyday', 'daily', '*'}


class ImportError(Exception):
    pass


def _parse_time(val: str) -> str:
    val = str(val).strip()
    # Попробуем разные форматы
    for fmt in ('%H:%M', '%H.%M', '%H-%M'):
        try:
            return datetime.strptime(val, fmt).strftime('%H:%M')
        except ValueError:
            pass
    # Если просто число типа "900" или "1430"
    val_clean = val.replace(':', '').replace('.', '').replace('-', '')
    if val_clean.isdigit():
        if len(val_clean) <= 2:
            return f"{int(val_clean):02d}:00"
        elif len(val_clean) == 3:
            return f"0{val_clean[0]}:{val_clean[1:]}"
        elif len(val_clean) == 4:
            return f"{val_clean[:2]}:{val_clean[2:]}"
    raise ImportError(f"Не удалось распознать время: '{val}'. Используй формат ЧЧ:ММ")


def _parse_day(val: str) -> list:
    val = str(val).strip().lower()
    if val in EVERY_DAY_ALIASES:
        return list(range(7))
    if val in DAY_MAP:
        return [DAY_MAP[val]]
    raise ImportError(f"Не удалось распознать день: '{val}'. Используй: пн вт ср чт пт сб вс или каждый")


def _parse_rows(rows) -> list:
    """Принимает итерируемый объект строк, возвращает список заданий."""
    tasks = []
    errors = []

    for i, row in enumerate(rows, start=2):  # start=2 т.к. строка 1 — заголовок
        # Пропускаем пустые строки
        cells = [str(c).strip() if c is not None else '' for c in row]
        if not any(cells):
            continue
        # Пропускаем строки-заголовки
        if cells[0].lower() in ('день', 'day', 'день недели', '#'):
            continue

        if len(cells) < 4:
            errors.append(f"Строка {i}: недостаточно колонок (нужно минимум 4)")
            continue

        day_str, name, start_str, end_str = cells[0], cells[1], cells[2], cells[3]
        description = cells[4] if len(cells) > 4 else ''

        if not name:
            errors.append(f"Строка {i}: пустое название задания")
            continue

        try:
            days = _parse_day(day_str)
        except ImportError as e:
            errors.append(f"Строка {i}: {e}")
            continue

        try:
            start_time = _parse_time(start_str)
        except ImportError as e:
            errors.append(f"Строка {i}: {e}")
            continue

        try:
            end_time = _parse_time(end_str)
        except ImportError as e:
            errors.append(f"Строка {i}: {e}")
            continue

        for day in days:
            tasks.append({
                'day_of_week': day,
                'name': name,
                'start_time': start_time,
                'end_time': end_time,
                'description': description,
            })

    return tasks, errors


def parse_xlsx(file_bytes: bytes) -> tuple:
    """Парсит Excel файл. Возвращает (tasks, errors)."""
    try:
        import openpyxl
    except ImportError:
        raise ImportError("openpyxl не установлен")

    try:
        wb = openpyxl.load_workbook(io.BytesIO(file_bytes), data_only=True)
        ws = wb.active
        rows = list(ws.iter_rows(min_row=2, values_only=True))
        return _parse_rows(rows)
    except Exception as e:
        raise ImportError(f"Ошибка чтения Excel файла: {e}")


def parse_csv(file_bytes: bytes) -> tuple:
    """Парсит CSV файл. Возвращает (tasks, errors)."""
    try:
        # Пробуем UTF-8, потом cp1251 (Windows)
        for encoding in ('utf-8-sig', 'utf-8', 'cp1251', 'latin-1'):
            try:
                text = file_bytes.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            raise ImportError("Не удалось определить кодировку CSV файла")

        # Определяем разделитель
        sample = text[:1024]
        dialect = csv.Sniffer().sniff(sample, delimiters=',;\t|')
        reader = csv.reader(io.StringIO(text), dialect)
        rows = list(reader)[1:]  # пропускаем заголовок
        return _parse_rows(rows)
    except ImportError:
        raise
    except Exception as e:
        raise ImportError(f"Ошибка чтения CSV файла: {e}")
