"""
ai_handler.py — Интеграция с NVIDIA NIM API.

Использует NVIDIA Build (build.nvidia.com) — OpenAI-совместимый API.
Работает с любым ключом формата nvapi-*

Для работы:
  - NVIDIA_API_KEY: ключ с https://build.nvidia.com/settings/api-keys

Для голосовых сообщений (опционально):
  - OPENAI_API_KEY: для Whisper транскрипции (или отключить голос)
"""

import os
import json
import logging
import httpx
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)

NVIDIA_API_KEY  = os.getenv("NVIDIA_API_KEY", "")
NVIDIA_BASE_URL = "https://integrate.api.nvidia.com/v1"

# Модель: быстрая и бесплатная
# Быстрее: "meta/llama-3.1-8b-instruct"
# Лучше качество: "meta/llama-3.3-70b-instruct"
NVIDIA_MODEL = "meta/llama-3.1-8b-instruct"


def is_available() -> bool:
    return bool(NVIDIA_API_KEY)


def _check_key():
    if not NVIDIA_API_KEY:
        raise RuntimeError(
            "NVIDIA_API_KEY не задан! "
            "Получить бесплатно: https://build.nvidia.com/settings/api-keys"
        )


def _clean_json(raw: str) -> str:
    """Убирает ```json ... ``` обёртки."""
    raw = raw.strip()
    if raw.startswith("```"):
        parts = raw.split("```")
        raw = parts[1] if len(parts) > 1 else raw
        if raw.lower().startswith("json"):
            raw = raw[4:]
    return raw.strip()


# ── Базовый запрос к NVIDIA NIM ───────────────────────────────────────────────

async def _nvidia_chat(prompt: str, temperature: float = 0.3, max_tokens: int = 2048) -> str:
    """Отправляет промпт через NVIDIA NIM Chat Completions API."""
    _check_key()

    headers = {
        "Authorization": f"Bearer {NVIDIA_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": NVIDIA_MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }

    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.post(
            f"{NVIDIA_BASE_URL}/chat/completions",
            json=payload,
            headers=headers
        )
        if not resp.is_success:
            error_text = resp.text[:500]
            raise RuntimeError(f"NVIDIA API ошибка {resp.status_code}: {error_text}")

        data = resp.json()

    choices = data.get("choices", [])
    if not choices:
        raise RuntimeError(f"Пустой ответ от NVIDIA: {data}")
    return choices[0]["message"]["content"]


# ── Транскрипция голосового сообщения (NVIDIA Whisper) ────────────────────────

async def transcribe_voice(file_url: str) -> str:
    """Скачивает аудио и транскрибирует через NVIDIA Whisper."""
    _check_key()
    import base64

    # 1. Скачиваем файл
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.get(file_url)
        resp.raise_for_status()
        audio_bytes = resp.content

    # 2. Кодируем в Base64
    audio_b64 = base64.b64encode(audio_bytes).decode("utf-8")

    # 3. Отправляем в NVIDIA Whisper
    headers = {
        "Authorization": f"Bearer {NVIDIA_API_KEY}",
        "Accept": "application/json",
    }
    payload = {
        "model": "openai/whisper-large-v3",
        "messages": [
            {
                "role": "user",
                "content": f'Audio transcription. <audio src="data:audio/ogg;base64,{audio_b64}" />'
            }
        ],
        "max_tokens": 1024
    }

    # Примечание: Некоторые эндпоинты NIM для Whisper требуют multipart/form-data.
    # Но так как мы используем интеграционный эндпоинт, пробуем стандартный chat-style.
    # Если не сработает, переключимся на специализированный audio/transcriptions.
    
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.post(
                f"{NVIDIA_BASE_URL}/chat/completions",
                json=payload,
                headers=headers
            )
            
            if resp.status_code == 404 or "model_not_found" in resp.text:
                # Если chat-style не поддерживается, пробуем специализированный эндпоинт
                return await _nvidia_whisper_direct(audio_bytes)
                
            resp.raise_for_status()
            data = resp.json()
            return data["choices"][0]["message"]["content"].strip()
    except Exception as e:
        logger.error(f"[AI Voice] Ошибка Whisper: {e}")
        return await _nvidia_whisper_direct(audio_bytes)


async def _nvidia_whisper_direct(audio_bytes: bytes) -> str:
    """Альтернативный метод через эндпоинт аудио-транскрипции."""
    import io
    headers = {"Authorization": f"Bearer {NVIDIA_API_KEY}"}
    files = {"file": ("voice.ogg", io.BytesIO(audio_bytes), "audio/ogg")}
    data = {"model": "openai/whisper-large-v3", "language": "ru"}
    
    async with httpx.AsyncClient(timeout=60) as client:
        # У NVIDIA эндпоинты аудио могут отличаться, пробуем стандартный OpenAI-style
        resp = await client.post(
            f"{NVIDIA_BASE_URL}/audio/transcriptions",
            headers=headers,
            files=files,
            data=data
        )
        resp.raise_for_status()
        return resp.json().get("text", "")


# ── Анализ намерения ──────────────────────────────────────────────────────────

async def analyze_intent(text: str, today_str: str = None) -> dict:
    """
    Анализирует текст и возвращает dict с полями intent и данными задачи.

    intent варианты:
      - 'add_event'   → date, time, name, notify_admins, notify_players
      - 'add_cyclic'  → day_of_week (0-6), start_time, end_time, name
      - 'daily_plan'  → content, publish_time
      - 'unknown'
    """
    if not today_str:
        today_str = datetime.now().strftime("%d.%m.%Y")

    today_dt     = datetime.strptime(today_str, "%d.%m.%Y")
    tomorrow_str = (today_dt + timedelta(days=1)).strftime("%d.%m.%Y")
    day_names    = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
    weekday_today = today_dt.weekday()

    prompt = f"""Ты — умный ассистент администратора игрового клана Kingdom Guard.
Сегодня: {today_str} ({day_names[weekday_today]}). Завтра: {tomorrow_str}.

Администратор написал/надиктовал:
«{text}»

Определи ОДНО намерение (intent):
1. add_event — разовое событие (дата/время + название)
2. add_cyclic — регулярное задание (день недели + время)
3. daily_plan — план на день для игроков
4. unknown — непонятно

Правила:
add_event: name, date (ДД.ММ.ГГГГ, "сегодня"={today_str}, "завтра"={tomorrow_str}), time (ЧЧ:ММ), notify_admins="30,15,5", notify_players="0"
add_cyclic: name, day_of_week (0=пн..6=вс), start_time (ЧЧ:ММ), end_time (ЧЧ:ММ, если нет — +2.5ч)
daily_plan: content (с эмодзи и HTML: <b>, <i>), publish_time (ЧЧ:ММ, по умолч. "08:00")

Ответь ТОЛЬКО JSON без markdown и пояснений:
{{"intent":"add_event","name":"Башни","date":"{tomorrow_str}","time":"15:00","notify_admins":"30,15,5","notify_players":"0"}}"""

    try:
        raw = await _nvidia_chat(prompt, temperature=0.1, max_tokens=512)
        return json.loads(_clean_json(raw))
    except json.JSONDecodeError:
        # Пробуем найти JSON в ответе
        import re
        match = re.search(r'\{.*\}', raw, re.DOTALL)
        if match:
            try:
                return json.loads(match.group())
            except Exception:
                pass
        logger.error(f"[AI] Не удалось распарсить JSON из ответа: {raw[:200]}")
        return {"intent": "unknown"}
    except Exception as e:
        logger.error(f"[AI] Ошибка analyze_intent: {e}")
        return {"intent": "unknown"}


# ── Генерация плана на день ───────────────────────────────────────────────────

async def generate_daily_plan(raw_text: str, chat_title: str = "альянса") -> str:
    """Форматирует черновик плана в красивый текст для Telegram."""
    prompt = f"""Ты — помощник администратора клана Kingdom Guard.
Черновик плана на день для альянса «{chat_title}»:
«{raw_text}»

Оформи как красивый «План на день» для Telegram:
- HTML: <b>жирный</b>, <i>курсив</i>, <code>моноширинный</code>
- Эмодзи: ⚔️ бой, 💰 ресурсы, 🛡 защита, 🏆 турнир, ⏰ время, 🔥 важно
- Пронумеруй задачи
- Заголовок: 📋 <b>ПЛАН НА ДЕНЬ — {{date}}</b>
- Сохрани все упомянутые времена и задачи точно
- Только то что было в тексте, без домыслов

Верни ТОЛЬКО готовый текст, без JSON и пояснений."""

    try:
        return await _nvidia_chat(prompt, temperature=0.4, max_tokens=1024)
    except Exception as e:
        logger.error(f"[AI] Ошибка generate_daily_plan: {e}")
        return raw_text
