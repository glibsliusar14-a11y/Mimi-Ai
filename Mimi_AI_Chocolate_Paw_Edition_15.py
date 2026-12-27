# Mimi AI — Chocolate Paw Edition
# Pydroid 3 / Kivy 2.3+
# Если requests не установлен — поставь его через Pip в Pydroid 3.
# Ключи Gemini и Claude хранятся раздельно в личной папке приложения.

import os
import re
import json
import math
import time
import uuid
import shutil
import threading
import traceback

try:
    import requests
except ImportError:
    requests = None

from kivy.app import App
from kivy.clock import Clock
from kivy.animation import Animation
from kivy.metrics import dp, sp
from kivy.core.window import Window
from kivy.core.clipboard import Clipboard
from kivy.resources import resource_find
from kivy.properties import NumericProperty
from kivy.core.image import Image as CoreImage
from kivy.core.text import Label as CoreLabel
from kivy.graphics import Color, RoundedRectangle, Ellipse, Triangle, Line
from kivy.uix.floatlayout import FloatLayout
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.button import Button
from kivy.uix.label import Label
from kivy.uix.textinput import TextInput
from kivy.uix.scrollview import ScrollView
from kivy.uix.gridlayout import GridLayout
from kivy.uix.spinner import Spinner, SpinnerOption
from kivy.uix.modalview import ModalView
from kivy.uix.widget import Widget
from kivy.uix.filechooser import FileChooserListView


# ---------------------------------------------------------------------
# МОДЕЛИ И ПАРАМЕТРЫ
# ---------------------------------------------------------------------

PROVIDERS = ("Gemini", "Claude")

MODEL_OPTIONS = {
    "Gemini": {
        "Gemini 3.8 Flash": "gemini-3.8-flash",
        "Gemini 3.5 Flash-Lite": "gemini-3.5-flash-lite",
    },
    "Claude": {
        "Claude Haiku 5.5": "claude-haiku-5-5",
        "Claude Sonnet 5.6": "claude-sonnet-5-6",
    },
}

DEFAULT_MODELS = {
    "Gemini": "gemini-3.5-flash-lite",
    "Claude": "claude-haiku-5-5",
}

# Глубина ответа. Лимит токенов включает «размышления» модели,
# поэтому он заметно больше, чем видимый ответ.
DEPTHS = ("fast", "balanced", "deep")
MAX_TOKENS = {"fast": 8192, "balanced": 12000, "deep": 20000}
CLAUDE_EFFORT = {"fast": "low", "balanced": "medium", "deep": "high"}

FONT_SIZES = {"small": 13, "normal": 15, "large": 18}
LANGUAGES = ("ru", "uk", "en")

MAX_CHATS = 40
MAX_CHAT_MESSAGES = 200
CONTEXT_MESSAGES = 24
CONTEXT_CHARS = 60000

LOGO_CANDIDATE_NAMES = (
    "2986.jpg", "2986.jpeg", "2986.png",
    "mimi_logo.jpg", "mimi_logo.png", "logo.jpg", "logo.png",
)

GEMINI_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    "{model}:streamGenerateContent?alt=sse"
)
CLAUDE_URL = "https://api.anthropic.com/v1/messages"


# ---------------------------------------------------------------------
# ТЕКСТ: ОЧИСТКА И РАЗМЕТКА
# ---------------------------------------------------------------------

# Шрифт Kivy не умеет рисовать эмодзи (вместо них квадратики).
EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF"
    "\uFE00-\uFE0F\u200D\u20E3\U000E0000-\U000E007F]"
)
BOLD_RE = re.compile(r"(?<![\w*])\*\*(?=\S)(.+?)(?<=\S)\*\*(?![\w*])")


def clean_text(text):
    return EMOJI_RE.sub("", text).replace("\r", "").replace("\t", "    ")


def escape_text(text):
    return text.replace("&", "&amp;").replace("[", "&bl;").replace("]", "&br;")


def split_blocks(text):
    """Делит ответ на обычный текст и блоки кода ```."""
    blocks, buf, in_code = [], [], False

    def flush(kind):
        joined = "\n".join(buf).strip("\n")
        if joined.strip():
            blocks.append((kind, joined))
        buf.clear()

    for line in text.split("\n"):
        if line.lstrip().startswith("```"):
            flush("code" if in_code else "text")
            in_code = not in_code
            continue
        buf.append(line)
    flush("code" if in_code else "text")
    return blocks


def chunk_text(text, limit=1200):
    """Режет длинный текст на части: слишком высокий Label в Kivy не рисуется."""
    chunks, current, size = [], [], 0
    for line in text.split("\n"):
        while len(line) > limit:
            cut = line.rfind(" ", 0, limit)
            cut = cut if cut > limit // 2 else limit
            if current:
                chunks.append("\n".join(current))
                current, size = [], 0
            chunks.append(line[:cut])
            line = line[cut:].lstrip(" ")
        if current and size + len(line) + 1 > limit:
            chunks.append("\n".join(current))
            current, size = [], 0
        current.append(line)
        size += len(line) + 1
    if current:
        chunks.append("\n".join(current))
    return chunks


def to_markup(text):
    """Простой markdown (заголовки, списки, жирный, `код`) -> разметка Kivy."""
    result = []
    for line in text.split("\n"):
        heading = re.match(r"^\s*#{1,6}\s+(.*)$", line)
        if heading:
            title = heading.group(1).replace("**", "").replace("`", "")
            result.append("[b]" + escape_text(title) + "[/b]")
            continue
        line = re.sub(r"^(\s*)[*-]\s+", "\\1\u2022 ", line)
        pieces = re.split(r"(`[^`]+`)", line)
        for i, piece in enumerate(pieces):
            if len(piece) > 2 and piece.startswith("`") and piece.endswith("`"):
                pieces[i] = "[color=e8b48a]" + escape_text(piece[1:-1]) + "[/color]"
            else:
                pieces[i] = BOLD_RE.sub(r"[b]\1[/b]", escape_text(piece))
        result.append("".join(pieces))
    return "\n".join(result)


# ---------------------------------------------------------------------
# API: ЗАПРОСЫ С ПОТОКОВЫМ ОТВЕТОМ
# ---------------------------------------------------------------------

class ApiError(Exception):
    def __init__(self, kind, detail="", retry_after=None):
        super().__init__(detail or kind)
        self.kind = kind
        self.detail = str(detail)[:400]
        self.retry_after = retry_after


def classify_error(status, detail):
    low = str(detail).lower()
    if status in (401, 403) or (status == 400 and "api key" in low):
        return "bad_key"
    if status == 404:
        return "bad_model"
    if status == 429:
        return "rate"
    if status in (500, 502, 503, 504, 529):
        return "overloaded"
    return "http"


def build_messages(history):
    """Готовит контекст: склеивает соседние реплики одной роли, начинает с user."""
    items = []
    for item in history[-CONTEXT_MESSAGES:]:
        text = (item.get("prompt") or item.get("text") or "").strip()
        if not text:
            continue
        role = "user" if item.get("role") == "user" else "assistant"
        if items and items[-1][0] == role:
            items[-1][1] += "\n\n" + text
        else:
            items.append([role, text])
    while len(items) > 1 and sum(len(t) for _, t in items) > CONTEXT_CHARS:
        items.pop(0)
    while items and items[0][0] != "user":
        items.pop(0)
    return [{"role": role, "text": text} for role, text in items]


def gemini_level(model, depth):
    if depth == "fast":
        return "minimal" if "lite" in model else "low"
    return "high" if depth == "deep" else "medium"


def build_request(provider, key, model, system_prompt, messages, depth):
    """Возвращает (url, headers, body). temperature новые модели не принимают."""
    if provider == "Gemini":
        url = GEMINI_URL.format(model=model)
        headers = {"x-goog-api-key": key, "Content-Type": "application/json"}
        body = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [
                {"role": "user" if m["role"] == "user" else "model",
                 "parts": [{"text": m["text"]}]}
                for m in messages
            ],
            "generationConfig": {
                "maxOutputTokens": MAX_TOKENS[depth],
                "thinkingConfig": {"thinkingLevel": gemini_level(model, depth)},
            },
        }
    else:
        url = CLAUDE_URL
        headers = {
            "x-api-key": key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        body = {
            "model": model,
            "max_tokens": MAX_TOKENS[depth],
            "system": system_prompt,
            "messages": [{"role": m["role"], "content": m["text"]} for m in messages],
            "output_config": {"effort": CLAUDE_EFFORT[depth]},
            "stream": True,
        }
    return url, headers, body


def parse_event(provider, data):
    """Одно SSE-событие -> (текст, причина_остановки или None)."""
    if data.get("error"):
        err = data["error"] if isinstance(data["error"], dict) else {"message": data["error"]}
        status = err.get("code") if isinstance(err.get("code"), int) else 0
        if err.get("type") == "overloaded_error":
            status = 529
        elif err.get("type") == "rate_limit_error":
            status = 429
        detail = err.get("message", "")
        raise ApiError(classify_error(status, detail), detail)

    if provider == "Gemini":
        if (data.get("promptFeedback") or {}).get("blockReason"):
            return "", "refusal"
        candidate = (data.get("candidates") or [{}])[0]
        parts = (candidate.get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        reason = candidate.get("finishReason")
        if not reason:
            return text, None
        if reason == "MAX_TOKENS":
            return text, "max_tokens"
        if reason == "STOP":
            return text, "end"
        return text, "refusal"

    kind = data.get("type")
    delta = data.get("delta") or {}
    if kind == "content_block_delta" and delta.get("type") == "text_delta":
        return delta.get("text", ""), None
    if kind == "message_delta" and delta.get("stop_reason"):
        reason = delta["stop_reason"]
        if reason in ("max_tokens", "model_context_window_exceeded"):
            return "", "max_tokens"
        return "", "refusal" if reason == "refusal" else "end"
    return "", None


def _stream_once(provider, url, headers, body, on_text, cancel):
    response = requests.post(url, headers=headers, json=body, stream=True, timeout=(12, 120))
    try:
        if response.status_code != 200:
            try:
                detail = response.json()["error"]["message"]
            except (ValueError, KeyError, TypeError):
                detail = response.text[:400]
            retry = response.headers.get("retry-after", "")
            raise ApiError(
                classify_error(response.status_code, detail), detail,
                int(retry) if retry.isdigit() else None,
            )
        stop = None
        # Декодируем UTF-8 сами, иначе кириллица может превратиться в кракозябры.
        for raw in response.iter_lines(chunk_size=None):
            if cancel.is_set():
                return "cancelled"
            if not raw.startswith(b"data:"):
                continue
            try:
                data = json.loads(raw[5:].decode("utf-8", "replace"))
            except ValueError:
                continue
            text, reason = parse_event(provider, data)
            if text:
                on_text(text)
            stop = reason or stop
        return stop or "interrupted"
    finally:
        response.close()


def stream_reply(provider, key, model, system_prompt, messages, depth, on_text, cancel):
    """Потоковый ответ с повтором при перегрузке. Возвращает причину остановки."""
    url, headers, body = build_request(provider, key, model, system_prompt, messages, depth)
    received = []

    def forward(text):
        received.append(True)
        on_text(text)

    for attempt in range(3):
        if cancel.is_set():
            return "cancelled"
        try:
            return _stream_once(provider, url, headers, body, forward, cancel)
        except ApiError as exc:
            if exc.kind not in ("rate", "overloaded") or received or attempt == 2:
                raise
            if cancel.wait(min(exc.retry_after or 2 * (attempt + 1), 20)):
                return "cancelled"
        except requests.exceptions.Timeout:
            raise ApiError("timeout")
        except requests.exceptions.ConnectionError:
            raise ApiError("offline")
        except requests.exceptions.RequestException as exc:
            raise ApiError("http", exc)


# ---------------------------------------------------------------------
# ХРАНЕНИЕ
# ---------------------------------------------------------------------

def clean_key(value):
    """Убирает пробелы и переносы, случайно попавшие при копировании."""
    return "".join(str(value or "").split())


def read_settings(path):
    """Читает настройки; если файл повреждён — берёт резервную копию."""
    for candidate in (path, path + ".bak"):
        try:
            with open(candidate, "r", encoding="utf-8") as file:
                data = json.load(file)
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            continue
    return {}


def write_settings(path, data):
    """Безопасная запись: сбой посреди сохранения не уничтожит ключи и чаты."""
    temp = path + ".tmp"
    with open(temp, "w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False)
        file.flush()
        os.fsync(file.fileno())
    if os.path.exists(path):
        os.replace(path, path + ".bak")
    os.replace(temp, path)


def normalize_chats(raw):
    """Проверяет сохранённые чаты (в том числе из старой версии)."""
    chats = []
    for chat in raw if isinstance(raw, list) else []:
        if not isinstance(chat, dict):
            continue
        messages = [
            m for m in chat.get("messages", [])
            if isinstance(m, dict) and isinstance(m.get("text"), str)
        ]
        if messages:
            chats.append({
                "id": str(chat.get("id") or uuid.uuid4().hex),
                "title": str(chat.get("title") or "Чат"),
                "messages": messages,
            })
    return chats[:MAX_CHATS]


class Job:
    """Один запрос к ИИ: фоновый поток только пишет сюда, интерфейс читает."""

    def __init__(self):
        self.parts = []
        self.cancel = threading.Event()
        self.bubble = None
        self.poll = None
        self.shown = 0
        self.previous = None  # прежний ответ при «Другой ответ»


# ---------------------------------------------------------------------
# CHOCOLATE PALETTE
# ---------------------------------------------------------------------

BG = (0.062, 0.032, 0.020, 1)
BG_DEEP = (0.095, 0.052, 0.033, 1)
CARD = (0.145, 0.080, 0.050, 0.95)
CARD_SOLID = (0.175, 0.098, 0.062, 1)
CARD_HOVER = (0.245, 0.142, 0.090, 1)
ACCENT = (0.62, 0.365, 0.215, 1)
ACCENT_DARK = (0.28, 0.155, 0.095, 1)
ACCENT_LIGHT = (0.80, 0.54, 0.36, 1)
CREAM = (0.99, 0.94, 0.87, 1)
MUTED = (0.76, 0.64, 0.52, 1)
PAW_COLOR = (0.70, 0.45, 0.28)


TEXTS = {
    "ru": {
        "menu": "МЕНЮ", "settings": "Настройки", "chats": "Чаты",
        "new": "Новый чат", "clear": "Сбросить чат", "math": "Математика",
        "about": "О Mimi AI", "updates": "Обновление", "close": "Закрыть шторку",
        "send": "ОТПРАВИТЬ", "hint": "Напиши Мими...",
        "key": "API-КЛЮЧ", "save_key": "СОХРАНИТЬ",
        "key_hint": "API-ключ для {provider}",
        "key_saved": "Ключ сохранён на устройстве.",
        "no_key": "Добавь API-ключ выбранного сервиса в настройках.",
        "thinking": "Мими отвечает...", "language": "Язык интерфейса",
        "provider": "ИИ-ПРОВАЙДЕР", "model": "МОДЕЛЬ",
        "send_anim": "Анимация кнопки отправки",
        "anim_rotate": "Поворот стрелки",
        "anim_fade": "Плавное появление",
        "settings_title": "НАСТРОЙКИ MIMI AI",
        "settings_tip": "API-КЛЮЧИ ТЕПЕРЬ НАХОДЯТСЯ В ЛЕВОЙ ШТОРКЕ.\nУ каждого провайдера свой отдельный ключ.",
        "sec_chat": "ОБЩЕНИЕ",
        "sec_tools": "ИНСТРУМЕНТЫ",
        "sec_app": "ПРИЛОЖЕНИЕ",
        "sec_ai": "ПОДКЛЮЧЕНИЕ ИИ",
        "drawer_footer": "КОСТОЧКИ  •  ЛАПКИ  •  СЕРДЕЧКИ  •  ЗВЁЗДЫ",
        "you": "ТЫ",
        "neutral": "Нейтральный режим", "save": "Сохранить",
        "cancel": "Отмена", "math_intro": "Введи пример или задачу. Мими решит и объяснит шаги.",
        "math_hint": "Например: 125 × 8 или 3/4 + 1/2", "solve": "РЕШИТЬ",
        "thinking_tool": "Глубокое мышление",
        "thinking_intro": "Опиши вопрос или идею. Мими проанализирует её глубоко и разложит по полочкам.",
        "thinking_hint": "Например: Как лучше выучить Python с нуля?",
        "thinking_go": "РАЗОБРАТЬ",
        "coding_tool": "Кодинг",
        "coding_intro": "Опиши задачу, вставь код или ошибку. Мими поможет написать и исправить.",
        "coding_hint": "Например: Почему в Python возникает IndexError?",
        "coding_go": "ПОМОЧЬ С КОДОМ",
        "translate_tool": "Переводчик",
        "translate_intro": "Вставь текст для перевода. Мими переведёт естественно и точно.",
        "translate_hint": "Вставь текст или фразу...",
        "translate_go": "ПЕРЕВЕСТИ",
        "summary_tool": "Краткий пересказ",
        "summary_intro": "Вставь длинный текст. Мими выделит главную мысль и ключевые пункты.",
        "summary_hint": "Вставь текст для пересказа...",
        "summary_go": "СОКРАТИТЬ",
        "empty": "Привет! Я Мими. Рада тебя видеть! ^_^",
        "no_chats": "Сохранённых чатов пока нет.",
        "about_text": "MIMI AI\n\nМими — твоя ИИ-помощница с дружелюбным и озорным характером.\n\nОБЩЕНИЕ\nМими поддерживает разговор, отвечает на вопросы и помогает разбираться в разных темах.\n\nМАТЕМАТИКА\nРешает примеры, дроби, проценты и уравнения. Может объяснять решение по шагам.\n\nПРОГРАММИРОВАНИЕ\nПомогает с Python, написанием программ и поиском ошибок.\n\nУЧЁБА\nПомогает со школьными предметами и английским.\n\nТЕХНОЛОГИИ\nОбъясняет работу телефонов, приложений и компьютеров.\n\nНАСТРОЙКИ\nМожно выбрать Gemini или Claude, модель, язык и нейтральный режим. Для каждого сервиса используется свой API-ключ.\n\nДИЗАЙН\nШоколадная тема с декоративными лапками и косточками.",
        "lib_missing": "Не установлена библиотека requests. Установи requests через Pip в Pydroid 3.",
        "overloaded": "Сервис сейчас перегружен. Попробуй другую модель или повтори запрос позже.",
        "new_chat_wait": "Сначала дождись ответа Мими.",
        "status_ready": "ГОТОВА К ОБЩЕНИЮ",
        "updates_text": "MIMI AI — CHOCOLATE PAW EDITION\n\nВ этой версии обновлено оформление приложения.\n\n• Косточки, лапки, сердечки и звёздочки на фоне.\n• Обновлённая боковая шторка.\n• API-ключи теперь находятся в шторке.\n• Более удобные настройки Gemini и Claude.\n• Выбор логотипа прямо из памяти телефона.",
        "api_error": "Ошибка API",
        "quick_title": "С чего начнём?",
        "q1": "Придумай короткую историю",
        "q2": "Помоги с математикой",
        "q3": "Расскажи интересный факт",
        "q4": "Помоги с Python",
        "logo_btn": "Выбрать логотип",
        "logo_title": "ВЫБОР ЛОГОТИПА",
        "logo_hint": "Выбери картинку (например, 2986.jpg) или укажи путь:",
        "logo_path_hint": "Путь к картинке (.jpg / .png)",
        "logo_apply": "Установить",
        "logo_saved": "Логотип сохранён!",
        "logo_not_found": "Файл не найден. Проверь путь.",
        "logo_tap": "НАЖМИ\n+ ЛОГО",
    },
    "uk": {
        "menu": "МЕНЮ", "settings": "Налаштування", "chats": "Чати",
        "new": "Новий чат", "clear": "Скинути чат", "math": "Математика",
        "about": "Про Mimi AI", "updates": "Оновлення", "close": "Закрити меню",
        "send": "НАДІСЛАТИ", "hint": "Напиши Мімі...",
        "key": "API-КЛЮЧ", "save_key": "ЗБЕРЕГТИ",
        "key_hint": "API-ключ для {provider}",
        "key_saved": "Ключ збережено на пристрої.",
        "no_key": "Додай API-ключ обраного сервісу в налаштуваннях.",
        "thinking": "Мімі відповідає...", "language": "Мова інтерфейсу",
        "provider": "ШІ-ПРОВАЙДЕР", "model": "МОДЕЛЬ",
        "send_anim": "Анімація кнопки надсилання",
        "anim_rotate": "Поворот стрілки",
        "anim_fade": "Плавна поява",
        "settings_title": "НАЛАШТУВАННЯ MIMI AI",
        "settings_tip": "API-КЛЮЧІ ТЕПЕР ЗНАХОДЯТЬСЯ У ЛІВОМУ МЕНЮ.\nУ кожного провайдера свій окремий ключ.",
        "sec_chat": "СПІЛКУВАННЯ",
        "sec_tools": "ІНСТРУМЕНТИ",
        "sec_app": "ДОДАТОК",
        "sec_ai": "ПІДКЛЮЧЕННЯ ШІ",
        "drawer_footer": "КІСТОЧКИ  •  ЛАПКИ  •  СЕРДЕЧКА  •  ЗІРКИ",
        "you": "ТИ",
        "neutral": "Нейтральний режим", "save": "Зберегти",
        "cancel": "Скасувати", "math_intro": "Введи приклад або задачу. Мімі розв'яже й пояснить кроки.",
        "math_hint": "Наприклад: 125 × 8 або 3/4 + 1/2", "solve": "РОЗВ'ЯЗАТИ",
        "thinking_tool": "Глибоке мислення",
        "thinking_intro": "Опиши питання або ідею. Мімі проаналізує її глибоко й розкладе по поличках.",
        "thinking_hint": "Наприклад: Як краще вивчити Python з нуля?",
        "thinking_go": "РОЗІБРАТИ",
        "coding_tool": "Кодинг",
        "coding_intro": "Опиши задачу, встав код або помилку. Мімі допоможе написати й виправити.",
        "coding_hint": "Наприклад: Чому в Python виникає IndexError?",
        "coding_go": "ДОПОМОГТИ З КОДОМ",
        "translate_tool": "Перекладач",
        "translate_intro": "Встав текст для перекладу. Мімі перекладе природно й точно.",
        "translate_hint": "Встав текст або фразу...",
        "translate_go": "ПЕРЕКЛАСТИ",
        "summary_tool": "Короткий переказ",
        "summary_intro": "Встав довгий текст. Мімі виділить головну думку та ключові пункти.",
        "summary_hint": "Встав текст для переказу...",
        "summary_go": "СКОРОТИТИ",
        "empty": "Привіт! Я Мімі. Рада тебе бачити! ^_^",
        "no_chats": "Збережених чатів поки немає.",
        "about_text": "MIMI AI\n\nМімі — твоя ШІ-помічниця з дружнім і пустотливим характером.\n\nСПІЛКУВАННЯ\nПідтримує розмову, відповідає на запитання та допомагає розбиратися в різних темах.\n\nМАТЕМАТИКА\nРозв'язує приклади, дроби, відсотки й рівняння та пояснює кроки.\n\nПРОГРАМУВАННЯ\nДопомагає з Python і пошуком помилок.\n\nНАВЧАННЯ ТА ТЕХНОЛОГІЇ\nДопомагає зі шкільними предметами, телефонами, програмами та комп'ютерами.\n\nУ НАЛАШТУВАННЯХ можна вибрати Gemini або Claude, модель, мову та нейтральний режим.",
        "lib_missing": "Не встановлено requests. Встанови requests через Pip у Pydroid 3.",
        "overloaded": "Сервіс зараз перевантажений. Спробуй іншу модель або пізніше.",
        "new_chat_wait": "Спочатку дочекайся відповіді Мімі.",
        "status_ready": "ГОТОВА ДО СПІЛКУВАННЯ",
        "updates_text": "MIMI AI — CHOCOLATE PAW EDITION\n\nУ цій версії оновлено оформлення програми.\n\n• Кісточки, лапки, сердечка та зірочки на тлі.\n• Оновлене бічне меню.\n• API-ключі тепер у меню.\n• Зручніші налаштування Gemini та Claude.\n• Вибір логотипа прямо з пам'яті телефону.",
        "api_error": "Помилка API",
        "quick_title": "З чого почнемо?",
        "q1": "Придумай коротку історію",
        "q2": "Допоможи з математикою",
        "q3": "Розкажи цікавий факт",
        "q4": "Допоможи з Python",
        "logo_btn": "Обрати логотип",
        "logo_title": "ВИБІР ЛОГОТИПА",
        "logo_hint": "Обери картинку (наприклад, 2986.jpg) або вкажи шлях:",
        "logo_path_hint": "Шлях до картинки (.jpg / .png)",
        "logo_apply": "Встановити",
        "logo_saved": "Логотип збережено!",
        "logo_not_found": "Файл не знайдено. Перевір шлях.",
        "logo_tap": "НАТИСНИ\n+ ЛОГО",
    },
    "en": {
        "menu": "MENU", "settings": "Settings", "chats": "Chats",
        "new": "New chat", "clear": "Clear chat", "math": "Mathematics",
        "about": "About Mimi AI", "updates": "Updates", "close": "Close menu",
        "send": "SEND", "hint": "Write to Mimi...",
        "key": "API KEY", "save_key": "SAVE",
        "key_hint": "API key for {provider}",
        "key_saved": "Key saved on this device.",
        "no_key": "Add the selected provider's API key in Settings.",
        "thinking": "Mimi is replying...", "language": "Interface language",
        "provider": "AI PROVIDER", "model": "MODEL",
        "send_anim": "Send button animation",
        "anim_rotate": "Arrow rotation",
        "anim_fade": "Smooth fade-in",
        "settings_title": "MIMI AI SETTINGS",
        "settings_tip": "API KEYS ARE NOW IN THE LEFT DRAWER.\nEach provider has its own separate key.",
        "sec_chat": "CHAT",
        "sec_tools": "TOOLS",
        "sec_app": "APP",
        "sec_ai": "AI CONNECTION",
        "drawer_footer": "BONES  •  PAWS  •  HEARTS  •  STARS",
        "you": "YOU",
        "neutral": "Neutral mode", "save": "Save",
        "cancel": "Cancel", "math_intro": "Enter a calculation or problem. Mimi will solve it step by step.",
        "math_hint": "Example: 125 * 8 or 3/4 + 1/2", "solve": "SOLVE",
        "thinking_tool": "Deep thinking",
        "thinking_intro": "Describe a question or idea. Mimi will analyze it carefully step by step.",
        "thinking_hint": "Example: What's the best way to learn Python from scratch?",
        "thinking_go": "ANALYZE",
        "coding_tool": "Coding",
        "coding_intro": "Describe a task, paste code or an error. Mimi will help write and fix it.",
        "coding_hint": "Example: Why do I get an IndexError in Python?",
        "coding_go": "HELP WITH CODE",
        "translate_tool": "Translator",
        "translate_intro": "Paste text to translate. Mimi will translate it naturally and accurately.",
        "translate_hint": "Paste text or a phrase...",
        "translate_go": "TRANSLATE",
        "summary_tool": "Summary",
        "summary_intro": "Paste a long text. Mimi will extract the main idea and key points.",
        "summary_hint": "Paste text to summarize...",
        "summary_go": "SUMMARIZE",
        "empty": "Hello! I'm Mimi. Good to see you! ^_^",
        "no_chats": "No saved chats yet.",
        "about_text": "MIMI AI\n\nMimi is your friendly AI assistant for conversation, study and programming.\n\nCHAT\nAnswers questions and explains different topics.\n\nMATHEMATICS\nSolves arithmetic, fractions, percentages and equations.\n\nPROGRAMMING\nHelps with Python and debugging.\n\nSETTINGS\nChoose Gemini or Claude, a model, language and neutral mode.",
        "lib_missing": "The requests library is missing. Install requests using Pydroid 3 Pip.",
        "overloaded": "The service is busy. Try another model or retry later.",
        "new_chat_wait": "Wait for Mimi's current reply first.",
        "status_ready": "READY TO CHAT",
        "updates_text": "MIMI AI — CHOCOLATE PAW EDITION\n\nThis version refreshes the app interface.\n\n• Bones, paws, hearts and stars in the backgrounds.\n• Redesigned side drawer.\n• API keys moved into the drawer.\n• Improved Gemini and Claude settings.\n• Built-in logo picker from device storage.",
        "api_error": "API error",
        "quick_title": "Where shall we start?",
        "q1": "Tell a short story",
        "q2": "Help with math",
        "q3": "Share a fun fact",
        "q4": "Help with Python",
        "logo_btn": "Choose logo",
        "logo_title": "CHOOSE LOGO",
        "logo_hint": "Pick an image (e.g. 2986.jpg) or enter path:",
        "logo_path_hint": "Path to image (.jpg / .png)",
        "logo_apply": "Set logo",
        "logo_saved": "Logo saved!",
        "logo_not_found": "File not found. Check the path.",
        "logo_tap": "TAP\n+ LOGO",
    },
}

# Новые и обновлённые строки
EXTRA_TEXTS = {
    "ru": {
        "online": "на связи", "typing": "печатает...", "hello": "Привет! Я Мими", "hello_neutral": "Здравствуйте!", "hello_sub": "О чём поговорим?",
        "anim_rotate": "Поворот", "anim_fade": "Появление",
        "settings_saved": "Настройки сохранены.",
        "copy": "Копировать", "copy_code": "Копировать код", "copied": "Скопировано.",
        "retry": "Повторить", "regen": "Другой ответ", "continue": "Продолжить",
        "continue_prompt": "Продолжи свой предыдущий ответ с того места, где он оборвался.",
        "open_menu": "Открыть меню и добавить ключ",
        "stopped": "Ответ остановлен.",
        "truncated": "Ответ получился слишком длинным и обрезался.",
        "interrupted": "Соединение прервалось, ответ неполный.",
        "refusal": "Модель отказалась отвечать на этот запрос.",
        "empty_answer": "Модель вернула пустой ответ.",
        "err_bad_key": "Ключ не принят. Проверь, что он верный и от выбранного сервиса.",
        "err_key_chars": "В ключе есть лишние символы (например, русские буквы). Вставь его заново.",
        "err_bad_model": "Эта модель недоступна для твоего ключа. Выбери другую в настройках.",
        "err_rate": "Достигнут лимит запросов. Подожди немного и повтори.",
        "err_timeout": "Превышено время ожидания. Проверь интернет и попробуй ещё раз.",
        "err_offline": "Нет соединения с сервисом. Проверь интернет.",
        "depth": "ГЛУБИНА ОТВЕТА", "depth_fast": "Быстро", "depth_balanced": "Обычно", "depth_deep": "Вдумчиво",
        "font": "РАЗМЕР ТЕКСТА", "font_small": "Мелкий", "font_normal": "Обычный", "font_large": "Крупный",
        "show": "Показать", "hide": "Скрыть",
        "delete": "Удалить", "sure": "Точно?",
        "clear_confirm": "Удалить этот чат без возможности восстановления?",
        "target": "Перевести на:",
        "save_failed": "Не удалось сохранить",
        "settings_tip": "API-ключи находятся в меню.\nУ каждого провайдера свой отдельный ключ.",
        "math_prompt": "Реши математический пример или задачу. Покажи решение по шагам и проверь ответ.\n\n{value}",
        "thinking_prompt": "Подробно и вдумчиво разбери этот вопрос: плюсы, минусы, варианты и понятный вывод.\n\n{value}",
        "coding_prompt": "Помоги с программированием. Объясни причину проблемы, покажи чистый рабочий код в блоке ``` и как его улучшить.\n\n{value}",
        "translate_prompt": "Переведи текст на {target}. Переводи естественно и точно, ответь только переводом.\n\n{value}",
        "summary_prompt": "Сделай краткий и понятный пересказ: главная мысль и ключевые пункты.\n\n{value}",
        "sys_mimi": "Ты Мими — дружелюбная, озорная вымышленная собачка-помощница. Иногда можешь шутливо сказать «гав» или обратиться «хозяин», но не постоянно.",
        "sys_neutral": "Ты дружелюбный и нейтральный ИИ-помощник. Не используй ролевые фразы.",
        "sys_rules": "Отвечай на русском языке, если пользователь не просит другой. Пиши понятно и по существу. Не используй эмодзи, таблицы, HTML и LaTeX: формулы пиши обычными символами. Код всегда помещай в блок ```. Если чего-то не знаешь, честно скажи.",
        "updates_text": "MIMI AI — CHOCOLATE PAW EDITION\n\nЧто нового:\n\n• Новый интерфейс и новая кнопка отправки.\n• Ответ появляется по мере написания, его можно остановить.\n• Чат сохраняется после закрытия приложения.\n• Копирование ответов и кода, повтор и продолжение.\n• Выбор глубины ответа и размера текста.\n• Многострочное поле ввода.\n• Удаление сохранённых чатов.\n• Понятные сообщения об ошибках.\n• Кнопка «Назад» закрывает меню и окна.",
    },
    "uk": {
        "online": "на зв'язку", "typing": "друкує...", "hello": "Привіт! Я Мімі", "hello_neutral": "Вітаю!", "hello_sub": "Про що поговоримо?",
        "anim_rotate": "Поворот", "anim_fade": "Поява",
        "settings_saved": "Налаштування збережено.",
        "copy": "Копіювати", "copy_code": "Копіювати код", "copied": "Скопійовано.",
        "retry": "Повторити", "regen": "Інша відповідь", "continue": "Продовжити",
        "continue_prompt": "Продовж свою попередню відповідь з того місця, де вона обірвалася.",
        "open_menu": "Відкрити меню й додати ключ",
        "stopped": "Відповідь зупинено.",
        "truncated": "Відповідь вийшла задовгою й обірвалася.",
        "interrupted": "З'єднання перервалося, відповідь неповна.",
        "refusal": "Модель відмовилася відповідати на цей запит.",
        "empty_answer": "Модель повернула порожню відповідь.",
        "err_bad_key": "Ключ не прийнято. Перевір, що він правильний і від обраного сервісу.",
        "err_key_chars": "У ключі є зайві символи (наприклад, кириличні літери). Встав його ще раз.",
        "err_bad_model": "Ця модель недоступна для твого ключа. Обери іншу в налаштуваннях.",
        "err_rate": "Досягнуто ліміт запитів. Зачекай трохи й повтори.",
        "err_timeout": "Перевищено час очікування. Перевір інтернет і спробуй ще раз.",
        "err_offline": "Немає з'єднання із сервісом. Перевір інтернет.",
        "depth": "ГЛИБИНА ВІДПОВІДІ", "depth_fast": "Швидко", "depth_balanced": "Звичайно", "depth_deep": "Вдумливо",
        "font": "РОЗМІР ТЕКСТУ", "font_small": "Дрібний", "font_normal": "Звичайний", "font_large": "Великий",
        "show": "Показати", "hide": "Сховати",
        "delete": "Видалити", "sure": "Точно?",
        "clear_confirm": "Видалити цей чат без можливості відновлення?",
        "target": "Перекласти на:",
        "save_failed": "Не вдалося зберегти",
        "settings_tip": "API-ключі знаходяться в лівому меню.\nУ кожного провайдера свій окремий ключ.",
        "math_prompt": "Розв'яжи математичний приклад або задачу. Покажи розв'язання по кроках і перевір відповідь.\n\n{value}",
        "thinking_prompt": "Детально й вдумливо розбери це питання: плюси, мінуси, варіанти та зрозумілий висновок.\n\n{value}",
        "coding_prompt": "Допоможи з програмуванням. Поясни причину проблеми, покажи чистий робочий код у блоці ``` і як його покращити.\n\n{value}",
        "translate_prompt": "Переклади текст на {target}. Перекладай природно й точно, відповідай лише перекладом.\n\n{value}",
        "summary_prompt": "Зроби короткий і зрозумілий переказ: головна думка та ключові пункти.\n\n{value}",
        "sys_mimi": "Ти Мімі — дружня, пустотлива вигадана собачка-помічниця. Інколи можеш жартома сказати «гав» або звернутися «хазяїне», але не постійно.",
        "sys_neutral": "Ти дружній і нейтральний ШІ-помічник. Не використовуй рольові фрази.",
        "sys_rules": "Відповідай українською, якщо користувач не просить іншу мову. Пиши зрозуміло й по суті. Не використовуй емодзі, таблиці, HTML і LaTeX: формули пиши звичайними символами. Код завжди поміщай у блок ```. Якщо чогось не знаєш, чесно скажи.",
        "updates_text": "MIMI AI — CHOCOLATE PAW EDITION\n\nЩо нового:\n\n• Новий інтерфейс і нова кнопка надсилання.\n• Відповідь з'являється під час написання, її можна зупинити.\n• Чат зберігається після закриття програми.\n• Копіювання відповідей і коду, повтор і продовження.\n• Вибір глибини відповіді та розміру тексту.\n• Багаторядкове поле введення.\n• Видалення збережених чатів.\n• Зрозумілі повідомлення про помилки.\n• Кнопка «Назад» закриває меню й вікна.",
    },
    "en": {
        "online": "online", "typing": "typing...", "hello": "Hi! I'm Mimi", "hello_neutral": "Hello!", "hello_sub": "What shall we talk about?",
        "anim_rotate": "Rotate", "anim_fade": "Fade in",
        "settings_saved": "Settings saved.",
        "copy": "Copy", "copy_code": "Copy code", "copied": "Copied.",
        "retry": "Retry", "regen": "Another answer", "continue": "Continue",
        "continue_prompt": "Continue your previous answer from where it stopped.",
        "open_menu": "Open the menu and add a key",
        "stopped": "Reply stopped.",
        "truncated": "The reply was too long and got cut off.",
        "interrupted": "The connection dropped, the reply is incomplete.",
        "refusal": "The model declined to answer this request.",
        "empty_answer": "The model returned an empty reply.",
        "err_bad_key": "The key was rejected. Check that it is correct and matches the provider.",
        "err_key_chars": "The key contains unexpected characters. Paste it again.",
        "err_bad_model": "This model is not available for your key. Pick another in Settings.",
        "err_rate": "Request limit reached. Wait a moment and retry.",
        "err_timeout": "The request timed out. Check your internet and retry.",
        "err_offline": "Cannot reach the service. Check your internet.",
        "depth": "REPLY DEPTH", "depth_fast": "Fast", "depth_balanced": "Balanced", "depth_deep": "Thorough",
        "font": "TEXT SIZE", "font_small": "Small", "font_normal": "Normal", "font_large": "Large",
        "show": "Show", "hide": "Hide",
        "delete": "Delete", "sure": "Sure?",
        "clear_confirm": "Delete this chat permanently?",
        "target": "Translate into:",
        "save_failed": "Could not save",
        "settings_tip": "API keys are in the menu.\nEach provider has its own separate key.",
        "math_prompt": "Solve this math problem. Show the steps and check the answer.\n\n{value}",
        "thinking_prompt": "Analyze this question thoroughly: pros, cons, options and a clear conclusion.\n\n{value}",
        "coding_prompt": "Help with programming. Explain the cause, show clean working code in a ``` block and how to improve it.\n\n{value}",
        "translate_prompt": "Translate the text into {target}. Keep it natural and accurate, reply with the translation only.\n\n{value}",
        "summary_prompt": "Summarize clearly: the main idea and key points.\n\n{value}",
        "sys_mimi": "You are Mimi, a friendly, playful fictional puppy assistant. You may occasionally say “woof”, but not all the time.",
        "sys_neutral": "You are a friendly, neutral AI assistant. Do not use role-play phrases.",
        "sys_rules": "Answer in English unless the user asks otherwise. Be clear and to the point. Do not use emoji, tables, HTML or LaTeX: write formulas with plain characters. Always put code in a ``` block. If you don't know something, say so.",
        "updates_text": "MIMI AI — CHOCOLATE PAW EDITION\n\nWhat's new:\n\n• New interface and a new send button.\n• Replies appear as they are written and can be stopped.\n• The chat survives closing the app.\n• Copy replies and code, retry and continue.\n• Choose reply depth and text size.\n• Multi-line input.\n• Delete saved chats.\n• Clear error messages.\n• The Back button closes menus and windows.",
    },
}
for _code, _strings in EXTRA_TEXTS.items():
    TEXTS[_code].update(_strings)

TRANSLATE_TARGETS = {
    "ru": ("русский", "английский", "украинский", "немецкий", "французский", "испанский", "японский"),
    "uk": ("українську", "англійську", "німецьку", "польську", "французьку", "іспанську", "японську"),
    "en": ("English", "Russian", "Ukrainian", "German", "French", "Spanish", "Japanese"),
}


# ---------------------------------------------------------------------
# БАЗОВЫЕ ЭЛЕМЕНТЫ
# ---------------------------------------------------------------------

LINE = (0.80, 0.56, 0.38, 0.20)  # тонкая рамка карточек


class RoundedButton(Button):
    """Скруглённая кнопка с мягкой подсветкой при нажатии."""

    def __init__(self, bg_color=CARD_HOVER, radius=14, border_color=None, **kwargs):
        super().__init__(**kwargs)
        self.background_normal = ""
        self.background_down = ""
        self.background_color = (0, 0, 0, 0)
        self._base_color = bg_color
        self._radius = dp(radius)
        with self.canvas.before:
            self._bg_tint = Color(*bg_color)
            self._bg_rect = RoundedRectangle(pos=self.pos, size=self.size, radius=[self._radius])
            Color(*(border_color or (0, 0, 0, 0)))
            self._border_line = Line(
                rounded_rectangle=(self.x, self.y, self.width, self.height, self._radius), width=1.0)
        self.bind(pos=self._update_bg, size=self._update_bg, state=self._on_state)

    def set_color(self, color):
        self._base_color = color
        self._bg_tint.rgba = color

    def _update_bg(self, *_):
        self._bg_rect.pos = self.pos
        self._bg_rect.size = self.size
        self._border_line.rounded_rectangle = (
            self.x, self.y, self.width, self.height, self._radius)

    def _on_state(self, _instance, value):
        r, g, b, a = self._base_color
        self._bg_tint.rgba = (
            (min(1, r + 0.08), min(1, g + 0.06), min(1, b + 0.05), max(a, 0.6))
            if value == "down" else self._base_color)


class IconButton(RoundedButton):
    """Круглая кнопка с нарисованным значком: menu, plus, close."""

    def __init__(self, kind, **kwargs):
        kwargs.setdefault("bg_color", (0.20, 0.115, 0.072, 0.9))
        kwargs.setdefault("size_hint", (None, None))
        kwargs.setdefault("size", (dp(40), dp(40)))
        super().__init__(radius=20, text="", **kwargs)
        self.kind = kind
        self.bind(pos=self._draw, size=self._draw)
        self._draw()

    def _draw(self, *_):
        cx, cy, s = self.center_x, self.center_y, dp(8)
        lines = {
            "menu": ([cx - s, cy + dp(6), cx + s, cy + dp(6)],
                     [cx - s, cy, cx + s * 0.4, cy],
                     [cx - s, cy - dp(6), cx + s, cy - dp(6)]),
            "plus": ([cx - s, cy, cx + s, cy], [cx, cy - s, cx, cy + s]),
            "close": ([cx - s * 0.7, cy - s * 0.7, cx + s * 0.7, cy + s * 0.7],
                      [cx - s * 0.7, cy + s * 0.7, cx + s * 0.7, cy - s * 0.7]),
        }[self.kind]
        self.canvas.after.clear()
        with self.canvas.after:
            Color(*CREAM)
            for points in lines:
                Line(points=points, width=dp(1.3), cap="round")


def arrow_points(cx, cy, size, angle, lift=0.0):
    """Стрелка вверх (древко и наконечник), повёрнутая на angle градусов."""
    shaft = [(0, -0.5), (0, 0.5)]
    head = [(-0.42, 0.08), (0, 0.5), (0.42, 0.08)]
    cos_a, sin_a = math.cos(math.radians(angle)), math.sin(math.radians(angle))

    def place(points):
        result = []
        for x, y in points:
            x, y = x * size, y * size
            result += [cx + x * cos_a - y * sin_a, cy + x * sin_a + y * cos_a + lift]
        return result

    return place(shaft), place(head)


class SendIconButton(RoundedButton):
    """Круглая кнопка отправки со стрелкой; во время ответа — квадрат «стоп»."""

    angle = NumericProperty(0)
    lift = NumericProperty(0)
    alpha = NumericProperty(1)

    IDLE = (0.27, 0.16, 0.10, 1)

    def __init__(self, **kwargs):
        kwargs.setdefault("size_hint", (None, None))
        kwargs.setdefault("size", (dp(48), dp(48)))
        super().__init__(bg_color=self.IDLE, radius=24, text="", **kwargs)
        self.generating = False
        self._state_key = None
        self.bind(pos=self._draw, size=self._draw,
                  angle=self._draw, lift=self._draw, alpha=self._draw)
        self._draw()

    def animate_for_text(self, has_text, mode="rotate"):
        """rotate: стрелка поворачивается вверх; fade: взлетает снизу и проявляется."""
        key = (has_text, mode, self.generating)
        if key == self._state_key:
            return  # не перезапускаем анимацию на каждой букве
        self._state_key = key
        Animation.cancel_all(self)
        self.set_color(ACCENT_LIGHT if has_text or self.generating else self.IDLE)
        self.lift, self.alpha = 0, 1
        if self.generating:
            self.angle = 0
        elif mode == "fade":
            self.angle = 0
            if has_text:
                self.lift, self.alpha = -dp(14), 0
                Animation(lift=0, alpha=1, d=0.45, t="out_back").start(self)
            else:
                self.alpha = 0.45
        else:
            target = 0 if has_text else -90
            Animation(angle=target, d=0.3, t="out_back").start(self)
        self._draw()

    def _draw(self, *_):
        cx, cy = self.center_x, self.center_y
        active = self._base_color == ACCENT_LIGHT
        r, g, b = BG[:3] if active else CREAM[:3]
        self.canvas.after.clear()
        with self.canvas.after:
            Color(r, g, b, max(0.0, min(1.0, self.alpha)))
            if self.generating:
                RoundedRectangle(pos=(cx - dp(7), cy - dp(7)), size=(dp(14), dp(14)), radius=[dp(3)])
            else:
                for points in arrow_points(cx, cy, dp(21), self.angle, self.lift):
                    Line(points=points, width=dp(1.7), cap="round", joint="round")


class ChocolateSpinnerOption(SpinnerOption):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.background_normal = ""
        self.background_down = ""
        self.background_color = (0.22, 0.125, 0.08, 1)
        self.color = CREAM
        self.font_size = "13sp"
        self.height = dp(42)


class ChocolateSpinner(Spinner):
    def __init__(self, **kwargs):
        kwargs.setdefault("option_cls", ChocolateSpinnerOption)
        kwargs.setdefault("color", CREAM)
        kwargs.setdefault("font_size", "13sp")
        super().__init__(**kwargs)
        self.background_normal = ""
        self.background_down = ""
        self.background_color = (0, 0, 0, 0)
        with self.canvas.before:
            Color(0.22, 0.125, 0.08, 1)
            self._bg_rect = RoundedRectangle(pos=self.pos, size=self.size, radius=[dp(12)])
        self.bind(pos=self._update_bg, size=self._update_bg)

    def _update_bg(self, *_):
        self._bg_rect.pos = self.pos
        self._bg_rect.size = self.size


class Segmented(BoxLayout):
    """Переключатель из нескольких вариантов в одну строку."""

    def __init__(self, options, value, on_change=None, **kwargs):
        kwargs.setdefault("size_hint_y", None)
        kwargs.setdefault("height", dp(42))
        super().__init__(spacing=dp(4), **kwargs)
        self.value = value
        self.on_change = on_change
        self.buttons = {}
        for option, text in options:
            button = RoundedButton(text=text, radius=11, color=CREAM, font_size="12sp")
            button.bind(on_release=lambda _b, v=option: self.select(v))
            self.buttons[option] = button
            self.add_widget(button)
        self._paint()

    def select(self, value):
        self.value = value
        self._paint()
        if self.on_change:
            self.on_change(value)

    def _paint(self):
        for option, button in self.buttons.items():
            chosen = option == self.value
            button.set_color(ACCENT if chosen else (0.22, 0.125, 0.08, 1))
            button.bold = chosen


class ChocolateToggle(Widget):
    """Переключатель вкл/выкл."""

    knob = NumericProperty(0)

    def __init__(self, active=False, **kwargs):
        super().__init__(size_hint=(None, None), size=(dp(52), dp(30)), **kwargs)
        self.active = bool(active)
        self.knob = 1.0 if self.active else 0.0
        self.bind(pos=self._draw, size=self._draw, knob=self._draw)
        self._draw()

    def _draw(self, *_):
        self.canvas.clear()
        with self.canvas:
            Color(*(ACCENT if self.active else (0.26, 0.155, 0.10, 1)))
            RoundedRectangle(pos=self.pos, size=self.size, radius=[dp(15)])
            Color(*CREAM)
            Ellipse(pos=(self.x + dp(4) + (self.width - dp(30)) * self.knob, self.y + dp(4)),
                    size=(dp(22), dp(22)))

    def on_touch_down(self, touch):
        if not self.collide_point(*touch.pos):
            return False
        self.active = not self.active
        Animation(knob=1.0 if self.active else 0.0, d=0.18, t="out_cubic").start(self)
        return True


def make_button(text, callback=None, color=CARD_HOVER, height=46, font_size="14sp", radius=14):
    widget = RoundedButton(
        text=text, bg_color=color, radius=radius, size_hint_y=None, height=dp(height),
        color=CREAM, font_size=font_size, bold=True)
    if callback:
        widget.bind(on_release=callback)
    return widget


class Panel(BoxLayout):
    def __init__(self, color=CARD, radius=18, border_color=None, **kwargs):
        super().__init__(**kwargs)
        self._radius = dp(radius)
        with self.canvas.before:
            Color(*color)
            self.bg_rect = RoundedRectangle(pos=self.pos, size=self.size, radius=[self._radius])
            Color(*(border_color or (0, 0, 0, 0)))
            self._border_line = Line(
                rounded_rectangle=(self.x, self.y, self.width, self.height, self._radius), width=1.0)
        self.bind(pos=self._update_bg, size=self._update_bg)

    def _update_bg(self, *_):
        self.bg_rect.pos = self.pos
        self.bg_rect.size = self.size
        self._border_line.rounded_rectangle = (
            self.x, self.y, self.width, self.height, self._radius)


# ---------------------------------------------------------------------
# ОРНАМЕНТ: лапки, косточки, сердечки, звёздочки
# ---------------------------------------------------------------------

def draw_ornament(kind, cx, cy, s):
    """Рисует значок размером s с центром (cx, cy) текущим цветом."""
    if kind == "paw":
        t = s * 0.2
        px, py = cx - t * 2.0, cy - t * 1.7
        for dx, dy in ((0, 1.45), (1.0, 2.1), (2.0, 2.1), (3.0, 1.45)):
            Ellipse(pos=(px + t * dx, py + t * dy), size=(t, t * 1.18))
        Ellipse(pos=(px + t * 0.55, py), size=(t * 2.9, t * 2.1))
    elif kind == "bone":
        w, h = s * 0.95, s * 0.5
        x, y = cx - w / 2, cy - h / 2
        RoundedRectangle(pos=(x + w * 0.2, y + h * 0.32), size=(w * 0.6, h * 0.36), radius=[dp(2)])
        for dx, dy in ((0, 0.45), (0.06, 0), (0.66, 0.45), (0.60, 0)):
            Ellipse(pos=(x + w * dx, y + h * dy), size=(w * 0.34, h * 0.55))
    elif kind == "heart":
        w, h = s * 0.8, s * 0.75
        x, y = cx - w / 2, cy - h / 2
        Ellipse(pos=(x, y + h * 0.43), size=(w * 0.56, h * 0.56))
        Ellipse(pos=(x + w * 0.44, y + h * 0.43), size=(w * 0.56, h * 0.56))
        Triangle(points=[x + w * 0.04, y + h * 0.64, x + w * 0.96, y + h * 0.64, x + w / 2, y])
    else:
        points = []
        for i in range(10):
            angle = -math.pi / 2 + i * math.pi / 5
            r = s * 0.45 if i % 2 == 0 else s * 0.2
            points += [cx + math.cos(angle) * r, cy + math.sin(angle) * r]
        Line(points=points, close=True, width=dp(1))


class MiniOrnament(Widget):
    def __init__(self, kind="paw", tint=ACCENT_LIGHT, **kwargs):
        kwargs.setdefault("size", (dp(24), dp(24)))
        super().__init__(size_hint=(None, None), **kwargs)
        self.kind = kind
        self.tint = tint
        self.bind(pos=self._draw, size=self._draw)
        self._draw()

    def _draw(self, *_):
        self.canvas.clear()
        with self.canvas:
            Color(self.tint[0], self.tint[1], self.tint[2], 0.95)
            draw_ornament(self.kind, self.center_x, self.center_y, min(self.width, self.height) * 0.85)


class Backdrop(Panel):
    """Спокойный неподвижный фон: не отвлекает от текста и не тратит батарею."""

    SPECS = (
        ("paw", 0.10, 0.84, 34), ("bone", 0.82, 0.78, 36), ("heart", 0.56, 0.69, 18),
        ("star", 0.16, 0.58, 22), ("paw", 0.88, 0.47, 30), ("bone", 0.22, 0.34, 32),
        ("heart", 0.80, 0.24, 24), ("star", 0.52, 0.15, 18), ("paw", 0.12, 0.10, 28),
    )

    def __init__(self, color=BG, **kwargs):
        kwargs.setdefault("radius", 0)
        super().__init__(color=color, **kwargs)
        self._color = color
        self.bind(pos=self._draw, size=self._draw)
        self._draw()

    def _draw(self, *_):
        self.canvas.before.clear()
        with self.canvas.before:
            Color(*self._color)
            RoundedRectangle(pos=self.pos, size=self.size, radius=[self._radius])
            Color(PAW_COLOR[0], PAW_COLOR[1], PAW_COLOR[2], 0.09)
            for kind, nx, ny, size in self.SPECS:
                draw_ornament(kind, self.x + nx * self.width, self.y + ny * self.height, dp(size))


class DrawerPanel(Backdrop):
    """Шторка не пропускает касания на затемнение под ней."""

    def on_touch_down(self, touch):
        inside = self.collide_point(*touch.pos)
        return bool(super().on_touch_down(touch)) or inside


# ---------------------------------------------------------------------
# АВАТАР И ИНДИКАТОР НАБОРА
# ---------------------------------------------------------------------

class Avatar(Widget):
    """Круглый логотип (обрезается по центру) или лапка, если картинки нет."""

    def __init__(self, source=None, diameter=40, **kwargs):
        super().__init__(size_hint=(None, None), size=(dp(diameter), dp(diameter)), **kwargs)
        self.texture = None
        self.bind(pos=self._draw, size=self._draw)
        self.set_source(source)

    _cache = {}

    def set_source(self, source):
        self.texture = None
        if source and os.path.isfile(source):
            key = (source, os.path.getmtime(source))
            if key not in Avatar._cache:  # картинку читаем с диска только один раз
                try:
                    texture = CoreImage(source, nocache=True).texture
                    side = min(texture.width, texture.height)
                    Avatar._cache[key] = texture.get_region(
                        (texture.width - side) // 2, (texture.height - side) // 2, side, side)
                except Exception:
                    Avatar._cache[key] = None  # битый файл: показываем лапку
            self.texture = Avatar._cache[key]
        self._draw()

    def _draw(self, *_):
        self.canvas.clear()
        radius = [min(self.width, self.height) / 2]
        with self.canvas:
            Color(*ACCENT)
            RoundedRectangle(pos=self.pos, size=self.size, radius=radius)
            if self.texture:
                Color(1, 1, 1, 1)
                edge = dp(2)
                RoundedRectangle(
                    texture=self.texture, pos=(self.x + edge, self.y + edge),
                    size=(self.width - edge * 2, self.height - edge * 2),
                    radius=[min(self.width, self.height) / 2 - edge])
            else:
                Color(*CREAM)
                draw_ornament("paw", self.center_x, self.center_y, self.width * 0.62)


class TypingDots(Widget):
    """Три мигающие точки, пока Мими думает."""

    def __init__(self, **kwargs):
        super().__init__(size_hint=(None, None), size=(dp(48), dp(22)), **kwargs)
        self._phase = 0.0
        self.bind(pos=self._draw, size=self._draw)
        self._event = Clock.schedule_interval(self._tick, 1.0 / 20)

    def _tick(self, dt):
        self._phase += dt
        self._draw()

    def _draw(self, *_):
        self.canvas.clear()
        with self.canvas:
            for i in range(3):
                wave = 0.5 + 0.5 * math.sin(self._phase * 6 - i * 1.1)
                Color(CREAM[0], CREAM[1], CREAM[2], 0.3 + 0.6 * wave)
                Ellipse(pos=(self.x + dp(2) + i * dp(13), self.y + dp(5) + dp(4) * wave),
                        size=(dp(7), dp(7)))

    def stop(self):
        self._event.cancel()


# ---------------------------------------------------------------------
# СООБЩЕНИЯ
# ---------------------------------------------------------------------

def mono_font():
    return "data/fonts/RobotoMono-Regular.ttf" if resource_find(
        "data/fonts/RobotoMono-Regular.ttf") else "Roboto"


def wrapped_label(**kwargs):
    """Label, который переносит строки по ширине и сам подбирает высоту."""
    kwargs.setdefault("halign", "left")
    label = Label(size_hint_y=None, valign="top", **kwargs)
    label.bind(width=lambda obj, value: setattr(obj, "text_size", (value, None)))
    label.bind(texture_size=lambda obj, value: setattr(obj, "height", value[1] + dp(3)))
    return label


def small_button(text, callback, width=None):
    button = RoundedButton(
        text=text, bg_color=(0.24, 0.14, 0.09, 0.75), radius=10, color=MUTED,
        font_size="11sp", size_hint_y=None, height=dp(30))
    if width:
        button.size_hint_x = None
        button.width = dp(width)
    button.bind(on_release=callback)
    return button


def make_input(**kwargs):
    options = dict(
        background_normal="", background_active="", background_color=CARD_SOLID,
        foreground_color=CREAM, hint_text_color=MUTED, cursor_color=CREAM,
        padding=(dp(10), dp(10)), font_size="14sp")
    options.update(kwargs)
    return TextInput(**options)


class MessageBubble(BoxLayout):
    """Мои сообщения — справа по ширине текста, ответы Мими — широкой карточкой."""

    def __init__(self, text, mine=False, name="", font_size=15, avatar=None,
                 copy_label="", code_label="", on_copy=None, **kwargs):
        super().__init__(orientation="vertical", size_hint_y=None,
                         padding=(dp(14), dp(10)), spacing=dp(6), **kwargs)
        self.bind(minimum_height=self.setter("height"))
        self.mine = mine
        self.raw = ""
        self.font_size = font_size
        self.code_label = code_label
        self.on_copy = None if mine else on_copy
        self._blocks = []
        self._dots = None
        self._extra = []
        self.actions = None

        shade = (0.47, 0.275, 0.165, 1) if mine else (0.15, 0.085, 0.054, 0.97)
        radius = [dp(20), dp(20), dp(6), dp(20)] if mine else [dp(6), dp(20), dp(20), dp(20)]
        with self.canvas.before:
            Color(*shade)
            self.rect = RoundedRectangle(pos=self.pos, size=self.size, radius=radius)
        self.bind(pos=self._update_rect, size=self._update_rect)

        if not mine:
            header = BoxLayout(size_hint_y=None, height=dp(22), spacing=dp(7))
            header.add_widget(Avatar(avatar, diameter=22))
            who = Label(text=name, color=ACCENT_LIGHT, bold=True, font_size="11sp",
                        halign="left", valign="middle")
            who.bind(size=lambda obj, value: setattr(obj, "text_size", value))
            header.add_widget(who)
            self.add_widget(header)
        self.body = BoxLayout(orientation="vertical", size_hint_y=None, spacing=dp(6))
        self.body.bind(minimum_height=self.body.setter("height"))
        self.add_widget(self.body)
        if self.on_copy:
            self.actions = BoxLayout(size_hint_y=None, height=dp(30), spacing=dp(6))
            self.actions.add_widget(small_button(copy_label, lambda *_: on_copy(self.raw)))
            self.add_widget(self.actions)
        self.set_text(text)

    def natural_width(self):
        """Ширина, при которой самая длинная строка помещается без переноса."""
        measure = CoreLabel(font_size=sp(self.font_size))
        longest = max(measure.get_extents(line)[0] for line in (self.raw or " ").split("\n"))
        return longest + dp(34)

    def set_typing(self):
        self.set_text("")
        self._dots = TypingDots()
        self.body.add_widget(self._dots)

    def stop_typing(self):
        if self._dots is not None:
            self._dots.stop()
            self.body.remove_widget(self._dots)
            self._dots = None

    def set_text(self, text):
        self.stop_typing()
        self.raw = text
        specs = []
        for kind, content in split_blocks(clean_text(text)):
            for chunk in chunk_text(content):
                specs.append((kind, chunk))
        # Переиспользуем виджеты: при потоковом ответе меняется только хвост.
        keep = 0
        while keep < min(len(specs), len(self._blocks)) and self._blocks[keep][0] == specs[keep][0]:
            kind, chunk = specs[keep]
            _old_kind, old_chunk, widget, label = self._blocks[keep]
            if old_chunk != chunk:
                label.text = to_markup(chunk) if kind == "text" else chunk
                self._blocks[keep] = (kind, chunk, widget, label)
            keep += 1
        for _kind, _chunk, widget, _label in self._blocks[keep:]:
            self.body.remove_widget(widget)
        del self._blocks[keep:]
        for kind, chunk in specs[keep:]:
            widget, label = self._make_block(kind, chunk)
            self.body.add_widget(widget)
            self._blocks.append((kind, chunk, widget, label))

    def _make_block(self, kind, chunk):
        if kind == "text":
            label = wrapped_label(text=to_markup(chunk), markup=True, color=CREAM,
                                  font_size=str(self.font_size) + "sp", line_height=1.12)
            return label, label
        box = Panel(color=(0.065, 0.035, 0.022, 1), radius=12, orientation="vertical",
                    size_hint_y=None, padding=dp(9), spacing=dp(5))
        box.bind(minimum_height=box.setter("height"))
        label = wrapped_label(text=chunk, color=(0.96, 0.86, 0.72, 1), font_name=mono_font(),
                              font_size=str(self.font_size - 2) + "sp")
        box.add_widget(label)
        if self.on_copy:
            box.add_widget(small_button(self.code_label, lambda *_: self.on_copy(label.text)))
        return box, label

    def add_actions(self, actions):
        self.remove_actions()
        if self.actions is None:
            self.actions = BoxLayout(size_hint_y=None, height=dp(30), spacing=dp(6))
            self.add_widget(self.actions)
        for text, callback in actions:
            button = small_button(text, callback)
            self._extra.append(button)
            self.actions.add_widget(button)

    def remove_actions(self):
        """Убирает временные кнопки; «Копировать» остаётся."""
        for button in self._extra:
            self.actions.remove_widget(button)
        self._extra = []
        if self.actions is not None and not self.actions.children:
            self.remove_widget(self.actions)
            self.actions = None

    def _update_rect(self, *_):
        self.rect.pos = self.pos
        self.rect.size = self.size


def right_aligned(bubble):
    """Строка, прижимающая мой пузырь вправо и подгоняющая его ширину."""
    row = BoxLayout(size_hint_y=None, height=bubble.height)
    bubble.size_hint_x = None
    bubble.bind(height=lambda _w, value: setattr(row, "height", value))

    def fit(_row, width):
        bubble.width = max(dp(56), min(width * 0.84, bubble.natural_width()))

    row.bind(width=fit)
    row.add_widget(Widget())
    row.add_widget(bubble)
    fit(row, row.width)
    return row


# ---------------------------------------------------------------------
# APPLICATION
# ---------------------------------------------------------------------

class MimiAIApp(App):
    def build(self):
        Window.clearcolor = BG
        Window.softinput_mode = "below_target"

        self.config_path = os.path.join(self.user_data_dir, "mimi_settings.json")
        self.lang = "ru"
        self.provider = "Gemini"
        self.models = dict(DEFAULT_MODELS)
        self.keys = {"Gemini": "", "Claude": ""}
        self.neutral_mode = False
        self.send_anim_mode = "rotate"
        self.depth = "balanced"
        self.font_key = "normal"
        self.logo_path = ""
        self.history = []
        self.saved_chats = []
        self.chat_id = uuid.uuid4().hex
        self.job = None
        self.drawer = None
        self.drawer_scrim = None
        self.drawer_key_input = None
        self.drawer_key_status = None
        self.quick_box = None
        self._action_bubbles = []
        self._popups = []
        self._logo_searched = False
        self._status_event = None

        self.load_settings()

        root = FloatLayout()
        self.pattern = Backdrop(color=BG, size_hint=(1, 1))
        root.add_widget(self.pattern)
        self.main = BoxLayout(
            orientation="vertical",
            padding=(dp(10), dp(9), dp(10), dp(8)), spacing=dp(7),
        )
        root.add_widget(self.main)
        self.root = root

        self.build_main_screen()
        Window.bind(on_keyboard=self.on_back_button)
        self.render_chat()
        return root

    def t(self, key):
        return TEXTS.get(self.lang, TEXTS["ru"]).get(key, key)

    @property
    def busy(self):
        return self.job is not None

    @property
    def model_id(self):
        return self.models[self.provider]

    def set_status(self, text, seconds=4):
        if self._status_event is not None:
            self._status_event.cancel()
            self._status_event = None
        self.status.text = text
        if text and seconds:
            self._status_event = Clock.schedule_once(
                lambda _dt: setattr(self.status, "text", ""), seconds)

    # -----------------------------------------------------------------
    # НАСТРОЙКИ И ЖИЗНЕННЫЙ ЦИКЛ
    # -----------------------------------------------------------------

    def load_settings(self):
        data = read_settings(self.config_path)

        def pick(name, allowed, default):
            value = data.get(name)
            return value if isinstance(value, str) and value in allowed else default

        self.lang = pick("lang", LANGUAGES, "ru")
        self.provider = pick("provider", PROVIDERS, "Gemini")
        self.send_anim_mode = pick("send_anim_mode", ("rotate", "fade"), "rotate")
        self.depth = pick("depth", DEPTHS, "balanced")
        self.font_key = pick("font", FONT_SIZES, "normal")
        keys = data.get("keys") if isinstance(data.get("keys"), dict) else {}
        models = data.get("models") if isinstance(data.get("models"), dict) else {}
        for provider in PROVIDERS:
            self.keys[provider] = clean_key(keys.get(provider, ""))
            if models.get(provider) in MODEL_OPTIONS[provider].values():
                self.models[provider] = models[provider]
        self.neutral_mode = bool(data.get("neutral_mode", False))
        self.logo_path = str(data.get("logo_path", "") or "")
        self.saved_chats = normalize_chats(data.get("saved_chats"))
        current = data.get("current_chat_id")
        for chat in self.saved_chats:
            if chat["id"] == current:
                self.chat_id = current
                self.history = list(chat["messages"])

    def save_settings(self):
        try:
            write_settings(self.config_path, {
                "lang": self.lang,
                "provider": self.provider,
                "keys": self.keys,
                "models": self.models,
                "neutral_mode": self.neutral_mode,
                "send_anim_mode": self.send_anim_mode,
                "depth": self.depth,
                "font": self.font_key,
                "logo_path": self.logo_path,
                "saved_chats": self.saved_chats[:MAX_CHATS],
                "current_chat_id": self.chat_id,
            })
        except OSError as exc:
            if hasattr(self, "status"):
                self.set_status(self.t("save_failed") + ": " + str(exc)[:100])

    def persist_chat(self):
        """Текущий чат всегда лежит первым в списке — без дублей и потерь."""
        if self.history:
            title = next(
                (m["text"] for m in self.history if m.get("role") == "user"), "Чат")
            self.saved_chats = [c for c in self.saved_chats if c["id"] != self.chat_id]
            self.saved_chats.insert(0, {
                "id": self.chat_id,
                "title": " ".join(title.split())[:38],
                "messages": self.history[-MAX_CHAT_MESSAGES:],
            })
            del self.saved_chats[MAX_CHATS:]
        self.save_settings()

    def on_pause(self):
        # Без этого Android может перезапускать приложение при сворачивании.
        self.store_typed_key()
        self.save_settings()
        return True

    def on_stop(self):
        if self.job is not None:
            self.stop_generation()
        self.save_settings()

    def on_back_button(self, _window, key, *_):
        if key != 27:
            return False
        if self._popups:
            self._popups[-1].dismiss()
            return True
        if self.drawer is not None:
            self.close_drawer()
            return True
        return False

    # -----------------------------------------------------------------
    # ГЛАВНЫЙ ЭКРАН
    # -----------------------------------------------------------------

    def build_main_screen(self):
        header = Panel(color=(0.13, 0.073, 0.047, 0.97), size_hint_y=None, height=dp(62),
                       padding=(dp(10), dp(9)), spacing=dp(8), radius=24)
        menu = IconButton("menu", pos_hint={"center_y": 0.5})
        menu.bind(on_release=self.open_drawer)
        self.header_avatar = Avatar(self.find_logo_path(), diameter=42, pos_hint={"center_y": 0.5})
        titles = BoxLayout(orientation="vertical")
        title = Label(text="[b]Mimi[/b] [color=e0a06f]AI[/color]", markup=True, color=CREAM,
                      font_size="17sp", halign="left", valign="bottom", shorten=True)
        self.header_sub = Label(text="", color=MUTED, font_size="11sp",
                                halign="left", valign="top", shorten=True)
        for label in (title, self.header_sub):
            label.bind(size=lambda obj, value: setattr(obj, "text_size", value))
            titles.add_widget(label)
        # Значок провайдера — нажатие открывает настройки.
        self.provider_badge = RoundedButton(
            text="", bg_color=(0.24, 0.14, 0.09, 0.9), radius=12, color=ACCENT_LIGHT,
            font_size="10sp", bold=True, size_hint=(None, None), size=(dp(60), dp(30)),
            pos_hint={"center_y": 0.5})
        self.provider_badge.bind(on_release=self.open_settings)
        fresh = IconButton("plus", pos_hint={"center_y": 0.5})
        fresh.bind(on_release=self.new_chat)
        for widget in (menu, self.header_avatar, titles, self.provider_badge, fresh):
            header.add_widget(widget)
        self.main.add_widget(header)

        self.scroll = ScrollView(do_scroll_x=False, bar_width=dp(3),
                                 scroll_type=["bars", "content"])
        self.message_list = GridLayout(cols=1, size_hint_y=None, spacing=dp(10),
                                       padding=(dp(2), dp(6), dp(2), dp(10)))
        self.message_list.bind(minimum_height=self.message_list.setter("height"))
        self.scroll.add_widget(self.message_list)
        self.main.add_widget(self.scroll)

        self.composer = Panel(color=(0.17, 0.098, 0.063, 0.99), border_color=LINE,
                              size_hint_y=None, height=dp(62),
                              padding=dp(7), spacing=dp(6), radius=31)
        self.entry = make_input(
            hint_text=self.t("hint"), multiline=True, background_color=(0, 0, 0, 0),
            padding=(dp(14), dp(13)), font_size="15sp")
        self.entry.bind(focus=self.on_entry_focus, text=self.on_entry_text,
                        minimum_height=self.resize_composer)
        self.send_button = SendIconButton(pos_hint={"y": 0})
        self.send_button.bind(on_release=self.on_send_button)
        self.send_button.animate_for_text(False, self.send_anim_mode)
        self.composer.add_widget(self.entry)
        self.composer.add_widget(self.send_button)
        self.main.add_widget(self.composer)

        self.status = Label(text="", color=MUTED, font_size="10sp",
                            size_hint_y=None, height=dp(16))
        self.main.add_widget(self.status)
        self.refresh_header()

    def refresh_header(self):
        self.provider_badge.text = self.provider.upper()
        self.header_sub.text = self.t("typing" if self.busy else "online")
        self.entry.hint_text = self.t("hint")

    def resize_composer(self, _entry, needed):
        """Поле ввода растёт вместе с текстом (до нескольких строк)."""
        self.composer.height = max(dp(62), min(dp(140), needed + dp(14)))

    def on_entry_text(self, _instance, value):
        self.send_button.animate_for_text(bool(value.strip()), self.send_anim_mode)

    def on_entry_focus(self, _instance, focused):
        if focused:
            self.scroll_to_end(0.2)

    def scroll_to_end(self, delay=0.1):
        def go(_dt):
            if self.message_list.height > self.scroll.height:
                self.scroll.scroll_y = 0
        Clock.schedule_once(go, delay)

    def add_bubble(self, text, mine=False, copyable=True):
        bubble = MessageBubble(
            text, mine=mine, name="Мими" if self.lang == "ru" else
            "Мімі" if self.lang == "uk" else "Mimi",
            font_size=FONT_SIZES[self.font_key], avatar=self.find_logo_path(),
            copy_label=self.t("copy"), code_label=self.t("copy_code"),
            on_copy=self.copy_text if copyable else None)
        widget = right_aligned(bubble) if mine else bubble
        widget.opacity = 0
        self.message_list.add_widget(widget)
        Animation(opacity=1, d=0.25, t="out_cubic").start(widget)
        self.scroll_to_end()
        return bubble

    def copy_text(self, text):
        Clipboard.copy(text)
        self.set_status(self.t("copied"))

    def set_actions(self, bubble, actions):
        bubble.add_actions(actions)
        self._action_bubbles.append(bubble)
        self.scroll_to_end()

    def clear_actions(self):
        for bubble in self._action_bubbles:
            bubble.remove_actions()
        self._action_bubbles = []

    def render_chat(self):
        for row in self.message_list.children:
            if isinstance(row, MessageBubble):
                row.stop_typing()
        self.message_list.clear_widgets()
        self._action_bubbles = []
        self.quick_box = None
        if not self.history:
            self.show_welcome()
            return
        bubble = None
        for item in self.history:
            bubble = self.add_bubble(item["text"], item.get("role") == "user")
        action = "retry" if self.history[-1].get("role") == "user" else "regen"
        self.set_actions(bubble, [(self.t(action), self.regenerate)])

    def show_welcome(self):
        """Пустой чат: аватар, приветствие и четыре быстрые подсказки."""
        box = BoxLayout(orientation="vertical", size_hint_y=None,
                        spacing=dp(8), padding=(dp(6), dp(18), dp(6), dp(6)))
        box.bind(minimum_height=box.setter("height"))
        avatar_row = BoxLayout(size_hint_y=None, height=dp(96))
        avatar_row.add_widget(Widget())
        avatar_row.add_widget(Avatar(self.find_logo_path(), diameter=96))
        avatar_row.add_widget(Widget())
        box.add_widget(avatar_row)
        hello = self.t("hello_neutral" if self.neutral_mode else "hello")
        box.add_widget(wrapped_label(text=hello, color=CREAM, font_size="23sp",
                                     bold=True, halign="center"))
        box.add_widget(wrapped_label(text=self.t("hello_sub"), color=MUTED,
                                     font_size="14sp", halign="center"))
        box.add_widget(Widget(size_hint_y=None, height=dp(8)))
        grid = GridLayout(cols=2, size_hint_y=None, spacing=dp(8),
                          row_default_height=dp(76), row_force_default=True)
        grid.bind(minimum_height=grid.setter("height"))
        for key, icon in zip(("q1", "q2", "q3", "q4"), ("heart", "star", "bone", "paw")):
            card = Panel(color=(0.17, 0.098, 0.063, 0.96), border_color=LINE,
                         orientation="vertical", padding=dp(6), radius=18)
            mark_row = BoxLayout(size_hint_y=None, height=dp(20), padding=(dp(5), 0))
            mark_row.add_widget(MiniOrnament(icon, size=(dp(20), dp(20))))
            mark_row.add_widget(Widget())
            text = self.t(key)
            button = RoundedButton(text=text, bg_color=(0, 0, 0, 0), radius=12, color=CREAM,
                                   font_size="12sp", halign="left", valign="middle")
            button.bind(size=lambda obj, value: setattr(obj, "text_size", (value[0] - dp(10), value[1])))
            button.bind(on_release=lambda _b, msg=text: self.submit(msg))
            card.add_widget(mark_row)
            card.add_widget(button)
            grid.add_widget(card)
        box.add_widget(grid)
        self.quick_box = box
        self.message_list.add_widget(box)

    def hide_welcome(self):
        if self.quick_box is not None:
            self.message_list.remove_widget(self.quick_box)
            self.quick_box = None

    # -----------------------------------------------------------------
    # ОТПРАВКА И ОТВЕТ
    # -----------------------------------------------------------------

    def on_send_button(self, *_):
        if self.busy:
            self.stop_generation()
        else:
            self.send_message()

    def send_message(self, *_):
        text = self.entry.text.strip()
        if text and self.submit(text):
            self.entry.text = ""

    def check_ready(self):
        """Есть ли всё для запроса; если нет — объясняет, что сделать."""
        key = self.keys.get(self.provider, "")
        problem = None
        if requests is None:
            problem = "lib_missing"
        elif not key:
            problem = "no_key"
        elif not key.isascii():
            problem = "err_key_chars"
        if problem is None:
            return True
        self.clear_actions()
        bubble = self.add_bubble(self.t(problem), copyable=False)
        if problem != "lib_missing":
            self.set_actions(bubble, [(self.t("open_menu"), self.open_drawer)])
        return False

    def submit(self, shown, prompt=None, depth=None):
        if self.busy:
            self.set_status(self.t("new_chat_wait"))
            return False
        if not self.check_ready():
            return False
        item = {"role": "user", "text": shown}
        if prompt:
            item["prompt"] = prompt
        if depth:
            item["depth"] = depth
        self.hide_welcome()
        if not self.history:
            self.message_list.clear_widgets()
            self._action_bubbles = []
        self.clear_actions()
        self.history.append(item)
        self.add_bubble(shown, True)
        self.persist_chat()
        self.start_generation()
        return True

    def regenerate(self, *_):
        if self.busy or not self.history or not self.check_ready():
            return
        previous = None
        if self.history[-1].get("role") == "assistant":
            previous = self.history.pop()
        self.render_chat()
        self.clear_actions()
        self.start_generation()
        self.job.previous = previous

    def system_prompt(self):
        persona = self.t("sys_neutral" if self.neutral_mode else "sys_mimi")
        return "{} {} Today: {}.".format(
            persona, self.t("sys_rules"), time.strftime("%Y-%m-%d"))

    def start_generation(self):
        last_user = next(
            (m for m in reversed(self.history) if m.get("role") == "user"), {})
        depth = last_user.get("depth")
        args = (
            self.provider, self.keys[self.provider], self.model_id,
            self.system_prompt(), build_messages(self.history),
            depth if depth in DEPTHS else self.depth,
        )
        job = Job()
        self.job = job
        job.bubble = self.add_bubble("", copyable=True)
        job.bubble.set_typing()
        self.send_button.generating = True
        self.send_button.animate_for_text(False, self.send_anim_mode)
        self.set_status("")
        self.refresh_header()
        job.poll = Clock.schedule_interval(self.poll_job, 0.15)
        threading.Thread(target=self.run_job, args=(job, args), daemon=True).start()

    def run_job(self, job, args):
        """Фоновый поток: интерфейс и историю отсюда не трогаем."""
        stop, error = None, None
        try:
            stop = stream_reply(*args, on_text=job.parts.append, cancel=job.cancel)
        except ApiError as exc:
            error = exc
        except Exception as exc:
            error = ApiError("http", exc)
        Clock.schedule_once(lambda _dt: self.finish_job(job, stop, error), 0)

    def poll_job(self, _dt):
        job = self.job
        if job is None or len(job.parts) == job.shown:
            return
        follow = self.scroll.scroll_y <= 0.05 or self.message_list.height <= self.scroll.height
        job.shown = len(job.parts)
        job.bubble.set_text("".join(job.parts))
        if follow:
            self.scroll_to_end(0)

    def error_text(self, error):
        names = {
            "bad_key": "err_bad_key", "bad_model": "err_bad_model", "rate": "err_rate",
            "overloaded": "overloaded", "timeout": "err_timeout", "offline": "err_offline",
        }
        if error.kind in names:
            return self.t(names[error.kind])
        return self.t("api_error") + ": " + error.detail

    def finish_job(self, job, stop, error):
        if job is not self.job:
            return  # запрос уже остановлен
        job.poll.cancel()
        self.job = None
        self.send_button.generating = False
        self.send_button.animate_for_text(bool(self.entry.text.strip()), self.send_anim_mode)
        self.set_status("")
        self.refresh_header()
        job.bubble.stop_typing()

        answer = "".join(job.parts).strip()
        notes = {"max_tokens": "truncated", "refusal": "refusal", "interrupted": "interrupted"}
        note = self.error_text(error) if error else (
            self.t(notes[stop]) if stop in notes else "")
        if stop == "cancelled":
            self.set_status(self.t("stopped"))
            note = "" if answer else self.t("stopped")

        if answer:
            self.history.append({"role": "assistant", "text": answer})
            job.bubble.set_text(answer)
            actions = [(self.t("regen"), self.regenerate)]
            if stop == "max_tokens":
                actions.insert(0, (self.t("continue"), lambda *_: self.submit(
                    self.t("continue"), prompt=self.t("continue_prompt"))))
            self.set_actions(job.bubble, actions)
            if note:
                self.set_status(note, 8)
            self.persist_chat()
        elif job.previous:
            # новый ответ не получен — возвращаем прежний
            self.history.append(job.previous)
            self.render_chat()
            self.set_status(note or self.t("empty_answer"), 8)
        else:
            job.bubble.set_text(note or self.t("empty_answer"))
            self.set_actions(job.bubble, [(self.t("retry"), self.regenerate)])

    def stop_generation(self):
        job = self.job
        if job is not None:
            job.cancel.set()
            self.finish_job(job, "cancelled", None)

    # -----------------------------------------------------------------
    # ЛОГОТИП
    # -----------------------------------------------------------------

    def find_logo_path(self):
        """Ищет логотип один раз за запуск, чтобы шторка не тормозила."""
        if self.logo_path and os.path.isfile(self.logo_path):
            return self.logo_path
        if self._logo_searched:
            return None
        self._logo_searched = True
        script_dir = os.path.dirname(os.path.abspath(__file__))
        folders = [self.user_data_dir, script_dir, os.getcwd()]
        for root in ("/storage/emulated/0", "/sdcard"):
            folders += [os.path.join(root, n) for n in
                        ("Media", "Download", "Downloads", "Pictures", "DCIM", "Documents")]
            folders.append(root)
        for folder in folders:
            for name in LOGO_CANDIDATE_NAMES:
                candidate = os.path.join(folder, name)
                if os.path.isfile(candidate):
                    return self.cache_logo(candidate)
        return None

    def cache_logo(self, src_path):
        """Копирует логотип во внутреннюю папку, чтобы он не пропадал."""
        try:
            ext = os.path.splitext(src_path)[1].lower() or ".jpg"
            dst = os.path.join(self.user_data_dir, "mimi_logo_saved" + ext)
            if os.path.abspath(src_path) != os.path.abspath(dst):
                shutil.copyfile(src_path, dst)
            self.logo_path = dst
        except OSError:
            self.logo_path = src_path
        self.save_settings()
        return self.logo_path

    def open_logo_picker(self, *_):
        self.close_drawer()
        content = BoxLayout(orientation="vertical", padding=dp(10), spacing=dp(7))
        content.add_widget(wrapped_label(
            text=self.t("logo_hint"), color=CREAM, font_size="11sp"))
        start_dir = next(
            (p for p in (
                "/storage/emulated/0/Download", "/storage/emulated/0/Pictures",
                "/storage/emulated/0/DCIM", "/storage/emulated/0",
                os.path.expanduser("~"),
            ) if os.path.isdir(p)), os.getcwd())
        chooser = FileChooserListView(
            path=start_dir,
            filters=["*.jpg", "*.jpeg", "*.png", "*.webp", "*.JPG", "*.JPEG", "*.PNG"])
        quick_row = BoxLayout(size_hint_y=None, height=dp(34), spacing=dp(5))
        for text, folder in (
            ("Download", "/storage/emulated/0/Download"),
            ("Pictures", "/storage/emulated/0/Pictures"),
            ("DCIM", "/storage/emulated/0/DCIM"),
            ("Media", "/storage/emulated/0/Media"),
            ("SD", "/storage/emulated/0"),
        ):
            quick_row.add_widget(small_button(
                text, lambda _b, d=folder: setattr(chooser, "path", d)
                if os.path.isdir(d) else None))
        content.add_widget(quick_row)
        content.add_widget(chooser)
        path_input = make_input(
            text=self.logo_path if os.path.isfile(self.logo_path) else "",
            hint_text=self.t("logo_path_hint"), multiline=False,
            size_hint_y=None, height=dp(40), font_size="12sp")
        content.add_widget(path_input)
        chooser.bind(selection=lambda _c, sel: setattr(path_input, "text", sel[0]) if sel else None)
        err_label = Label(text="", color=ACCENT_LIGHT, font_size="10sp",
                          size_hint_y=None, height=dp(18))
        content.add_widget(err_label)
        actions = BoxLayout(size_hint_y=None, height=dp(44), spacing=dp(8))
        apply_btn = make_button(self.t("logo_apply"), color=ACCENT, height=44, font_size="12sp")
        cancel_btn = make_button(self.t("cancel"), height=44, font_size="12sp")
        actions.add_widget(apply_btn)
        actions.add_widget(cancel_btn)
        content.add_widget(actions)
        popup = self.decorated_popup(
            self.t("logo_title"), content, size_hint=(0.94, 0.86), auto_dismiss=False)

        def apply_logo(*_):
            chosen = path_input.text.strip()
            if chosen and os.path.isfile(chosen):
                self.cache_logo(chosen)
                self.header_avatar.set_source(self.logo_path)
                if not self.busy:
                    self.render_chat()
                self.set_status(self.t("logo_saved"))
                popup.dismiss()
                Clock.schedule_once(lambda _dt: self.open_drawer(), 0.22)
            else:
                err_label.text = self.t("logo_not_found")

        apply_btn.bind(on_release=apply_logo)
        cancel_btn.bind(on_release=popup.dismiss)
        popup.open()

    # -----------------------------------------------------------------
    # ЛЕВАЯ ШТОРКА
    # -----------------------------------------------------------------

    def open_drawer(self, *_):
        if self.drawer is not None:
            return
        self.entry.focus = False
        self.drawer_scrim = Button(
            text="", background_normal="", background_down="",
            background_color=(0.015, 0.008, 0.004, 0.74))
        self.drawer_scrim.bind(on_release=self.close_drawer)
        self.root.add_widget(self.drawer_scrim)

        width = min(dp(310), Window.width * 0.86)
        drawer = DrawerPanel(
            color=(0.105, 0.058, 0.037, 1), orientation="vertical",
            size_hint=(None, 1), width=width, x=-width, y=0,
            padding=(dp(12), dp(12), dp(12), dp(10)), spacing=dp(7), radius=0)
        drawer.add_widget(self.build_hero())

        menu_scroll = ScrollView(do_scroll_x=False, bar_width=dp(2),
                                 scroll_type=["bars", "content"])
        menu_body = BoxLayout(orientation="vertical", size_hint_y=None, spacing=dp(6))
        menu_body.bind(minimum_height=menu_body.setter("height"))
        sections = (
            ("sec_chat", (("new", self.new_chat, "paw"), ("chats", self.open_chats, "heart"),
                          ("clear", self.clear_chat, "bone"))),
            ("sec_tools", (("math", self.open_math, "star"),
                           ("thinking_tool", self.open_deep_thinking, "paw"),
                           ("coding_tool", self.open_coding, "bone"),
                           ("translate_tool", self.open_translator, "heart"),
                           ("summary_tool", self.open_summary, "star"))),
            ("sec_app", (("settings", self.open_settings, "paw"), ("about", self.open_about, "heart"),
                         ("updates", self.open_updates, "star"))),
        )
        for section, items in sections:
            menu_body.add_widget(self.drawer_section(self.t(section)))
            for key, callback, icon in items:
                menu_body.add_widget(self.drawer_item(self.t(key), callback, icon))

        menu_body.add_widget(self.drawer_section(self.t("sec_ai")))
        menu_body.add_widget(self.build_api_card())
        menu_scroll.add_widget(menu_body)
        drawer.add_widget(menu_scroll)
        drawer.add_widget(Label(
            text=self.t("drawer_footer"), color=(0.72, 0.49, 0.34, 1),
            font_size="8sp", size_hint_y=None, height=dp(17)))
        drawer.add_widget(make_button(self.t("close"), self.close_drawer, ACCENT_DARK, 44, "11sp"))
        self.drawer = drawer
        self.root.add_widget(drawer)
        Animation(x=0, d=0.26, t="out_cubic").start(drawer)

    def build_hero(self):
        hero = Panel(color=(0.19, 0.11, 0.07, 0.97), size_hint_y=None, height=dp(104),
                     padding=dp(12), spacing=dp(12), radius=22)
        logo = FloatLayout(size_hint=(None, None), size=(dp(80), dp(80)))
        avatar = Avatar(self.find_logo_path(), diameter=80, pos_hint={"x": 0, "y": 0})
        tap = Button(text="", background_normal="", background_down="",
                     background_color=(0, 0, 0, 0), size_hint=(1, 1), pos_hint={"x": 0, "y": 0})
        tap.bind(on_release=self.open_logo_picker)
        logo.add_widget(avatar)
        logo.add_widget(tap)
        brand_box = BoxLayout(orientation="vertical", spacing=dp(2), padding=(0, dp(8)))
        brand = Label(text="[b]MIMI[/b] [color=e0a06f]AI[/color]", markup=True, color=CREAM,
                      font_size="22sp", halign="left", valign="bottom")
        author = Label(text="Character art by Typh", color=MUTED, font_size="10sp",
                       size_hint_y=None, height=dp(18), halign="left")
        for label in (brand, author):
            label.bind(size=lambda obj, value: setattr(obj, "text_size", value))
            brand_box.add_widget(label)
        hero.add_widget(logo)
        hero.add_widget(brand_box)
        return hero

    def build_api_card(self):
        card = Panel(
            color=(0.18, 0.103, 0.067, 0.96), border_color=(0.72, 0.48, 0.32, 0.34),
            orientation="vertical", size_hint_y=None, height=dp(168),
            padding=dp(9), spacing=dp(5), radius=15)
        spinner = ChocolateSpinner(text=self.provider, values=PROVIDERS,
                                   size_hint_y=None, height=dp(38))
        key_row = BoxLayout(size_hint_y=None, height=dp(39), spacing=dp(5))
        self.drawer_key_input = make_input(
            text=self.keys.get(self.provider, ""),
            hint_text=self.t("key_hint").format(provider=self.provider),
            password=True, multiline=False, font_size="12sp",
            background_color=(0.105, 0.062, 0.043, 1), padding=(dp(9), dp(9)))
        eye = small_button(self.t("show"), lambda *_: None, width=66)
        eye.height = dp(39)

        def toggle_key(*_):
            field = self.drawer_key_input
            field.password = not field.password
            eye.text = self.t("show" if field.password else "hide")

        eye.bind(on_release=toggle_key)
        key_row.add_widget(self.drawer_key_input)
        key_row.add_widget(eye)
        save = make_button(self.t("save_key"), self.save_key, ACCENT, 34, "10sp")
        self.drawer_key_status = Label(text="", color=ACCENT_LIGHT, font_size="9sp",
                                       size_hint_y=None, height=dp(16))
        for widget in (spinner, key_row, save, self.drawer_key_status):
            card.add_widget(widget)

        def change(_spinner, value):
            self.store_typed_key()
            self.provider = value
            self.drawer_key_input.text = self.keys.get(value, "")
            self.drawer_key_input.hint_text = self.t("key_hint").format(provider=value)
            self.drawer_key_status.text = ""
            self.refresh_header()
            self.save_settings()

        spinner.bind(text=change)
        return card

    def store_typed_key(self):
        """Введённый ключ не теряется, даже если не нажать «Сохранить»."""
        if self.drawer_key_input is not None:
            self.keys[self.provider] = clean_key(self.drawer_key_input.text)

    def save_key(self, *_):
        if self.drawer_key_input is None:
            return
        self.store_typed_key()
        self.save_settings()
        message = self.t("key_saved" if self.keys[self.provider].isascii() else "err_key_chars")
        self.set_status(message)
        self.drawer_key_status.text = message if len(message) < 45 else ""

    def drawer_section(self, text):
        label = Label(text=text, color=ACCENT_LIGHT, font_size="9sp", bold=True,
                      halign="left", size_hint_y=None, height=dp(22))
        label.bind(size=lambda obj, value: setattr(obj, "text_size", value))
        return label

    def drawer_item(self, text, callback, icon="paw"):
        row = Panel(color=(0.19, 0.11, 0.072, 0.85), size_hint_y=None, height=dp(48),
                    padding=(dp(12), 0), spacing=dp(10), radius=16)
        orn = MiniOrnament(icon, size=(dp(22), dp(22)), pos_hint={"center_y": 0.5})
        btn = RoundedButton(text=text, bg_color=(0, 0, 0, 0), radius=12, color=CREAM,
                            font_size="14sp", halign="left", valign="middle")
        btn.bind(size=lambda obj, value: setattr(obj, "text_size", value))
        btn.bind(on_release=callback)
        row.add_widget(orn)
        row.add_widget(btn)
        return row

    def close_drawer(self, *_):
        if self.drawer is None:
            return
        if self.drawer_key_input is not None:
            self.store_typed_key()
            self.drawer_key_input.focus = False
            self.drawer_key_input = None
            self.save_settings()
        drawer = self.drawer
        Animation.cancel_all(drawer)
        Animation(x=-drawer.width, d=0.18, t="in_cubic").start(drawer)
        Clock.schedule_once(lambda _dt: self.remove_drawer(drawer), 0.20)

    def remove_drawer(self, drawer):
        if drawer is not self.drawer:
            return
        self.root.remove_widget(drawer)
        if self.drawer_scrim is not None:
            self.root.remove_widget(self.drawer_scrim)
        self.drawer = None
        self.drawer_scrim = None

    # -----------------------------------------------------------------
    # НАСТРОЙКИ
    # -----------------------------------------------------------------

    def open_settings(self, *_):
        self.close_drawer()
        texts = []  # (виджет, функция(язык) -> текст) для смены языка на лету

        def tr(code, key):
            return TEXTS.get(code, TEXTS["ru"]).get(key, key)

        def localized(widget, make):
            widget.text = make(self.lang)
            texts.append((widget, make))
            return widget

        page = BoxLayout(orientation="vertical", spacing=dp(9))
        scroll = ScrollView(do_scroll_x=False, bar_width=dp(2),
                            scroll_type=["bars", "content"])
        body = BoxLayout(orientation="vertical", size_hint_y=None, spacing=dp(8))
        body.bind(minimum_height=body.setter("height"))

        def card(caption_key, content):
            panel = Panel(color=(0.17, 0.098, 0.063, 0.97), orientation="vertical",
                          size_hint_y=None, height=dp(88), padding=dp(10),
                          spacing=dp(6), radius=18)
            caption = localized(Label(color=ACCENT_LIGHT, bold=True, font_size="10sp",
                                      halign="left", valign="middle",
                                      size_hint_y=None, height=dp(20)),
                                lambda c: tr(c, caption_key))
            caption.bind(size=lambda obj, value: setattr(obj, "text_size", value))
            panel.add_widget(caption)
            panel.add_widget(content)
            body.add_widget(panel)
            return content

        def segmented(caption_key, values, current, prefix, **kwargs):
            control = Segmented([(v, "") for v in values], current, **kwargs)
            for value, button in control.buttons.items():
                localized(button, lambda c, v=value: tr(c, prefix + v))
            return control

        provider_sw = card("provider", Segmented([(p, p) for p in PROVIDERS], self.provider))
        current_name = next(
            n for n, m in MODEL_OPTIONS[self.provider].items() if m == self.model_id)
        model_sp = card("model", ChocolateSpinner(
            text=current_name, values=list(MODEL_OPTIONS[self.provider]),
            size_hint_y=None, height=dp(42)))
        lang_sw = card("language", Segmented(
            [("ru", "Русский"), ("uk", "Українська"), ("en", "English")], self.lang))
        depth_sw = segmented("depth", DEPTHS, self.depth, "depth_")
        card("depth", depth_sw)
        font_sw = segmented("font", tuple(FONT_SIZES), self.font_key, "font_")
        card("font", font_sw)

        # Анимация отправки: рядом живой пример, нажми на него для повтора.
        preview = SendIconButton()

        def play(mode):
            preview.animate_for_text(False, mode)
            Clock.schedule_once(lambda _dt: preview.animate_for_text(True, mode), 0.35)

        anim_row = BoxLayout(size_hint_y=None, height=dp(48), spacing=dp(8))
        anim_sw = segmented("send_anim", ("rotate", "fade"), self.send_anim_mode, "anim_",
                            on_change=play, pos_hint={"center_y": 0.5})
        anim_row.add_widget(anim_sw)
        anim_row.add_widget(preview)
        card("send_anim", anim_row)
        preview.parent.parent.height = dp(94)
        preview.bind(on_release=lambda *_: play(anim_sw.value))
        play(self.send_anim_mode)

        mode_card = Panel(color=(0.17, 0.098, 0.063, 0.97), size_hint_y=None, height=dp(62),
                          padding=(dp(12), dp(8)), spacing=dp(8), radius=18)
        mode_text = localized(Label(color=CREAM, font_size="13sp", halign="left",
                                    valign="middle"), lambda c: tr(c, "neutral"))
        mode_text.bind(size=lambda obj, value: setattr(obj, "text_size", value))
        mode_switch = ChocolateToggle(active=self.neutral_mode, pos_hint={"center_y": 0.5})
        mode_card.add_widget(mode_text)
        mode_card.add_widget(mode_switch)
        body.add_widget(mode_card)
        logo_btn = localized(make_button("", height=44, font_size="12sp"),
                             lambda c: tr(c, "logo_btn"))
        body.add_widget(logo_btn)
        body.add_widget(localized(wrapped_label(color=MUTED, font_size="11sp", halign="center"),
                                  lambda c: tr(c, "settings_tip")))
        scroll.add_widget(body)
        page.add_widget(scroll)

        actions = BoxLayout(size_hint_y=None, height=dp(46), spacing=dp(8))
        save_btn = localized(make_button("", color=ACCENT, font_size="13sp"),
                             lambda c: tr(c, "save"))
        cancel_btn = localized(make_button("", font_size="13sp"), lambda c: tr(c, "cancel"))
        actions.add_widget(cancel_btn)
        actions.add_widget(save_btn)
        page.add_widget(actions)
        popup = self.decorated_popup(
            self.t("settings"), page, size_hint=(0.96, 0.92), auto_dismiss=False)

        def change_lang(code):
            for widget, make in texts:
                widget.text = make(code)
            popup.heading.text = tr(code, "settings")

        def change_provider(value):
            model_sp.values = list(MODEL_OPTIONS[value])
            model_sp.text = next(
                n for n, m in MODEL_OPTIONS[value].items() if m == self.models[value])

        def apply(*_):
            self.provider = provider_sw.value
            self.models[self.provider] = MODEL_OPTIONS[self.provider].get(
                model_sp.text, DEFAULT_MODELS[self.provider])
            self.lang = lang_sw.value
            self.depth = depth_sw.value
            self.font_key = font_sw.value
            self.send_anim_mode = anim_sw.value
            self.neutral_mode = mode_switch.active
            popup.dismiss()
            self.refresh_header()
            self.send_button.animate_for_text(
                bool(self.entry.text.strip()), self.send_anim_mode)
            if not self.busy:
                self.render_chat()
            self.save_settings()
            self.set_status(self.t("settings_saved"))

        def open_picker(*_):
            popup.dismiss()
            Clock.schedule_once(lambda _dt: self.open_logo_picker(), 0.12)

        lang_sw.on_change = change_lang
        provider_sw.on_change = change_provider
        logo_btn.bind(on_release=open_picker)
        save_btn.bind(on_release=apply)
        cancel_btn.bind(on_release=popup.dismiss)
        popup.open()

    def decorated_popup(self, title, content, size_hint=(0.92, 0.75), pos_hint=None, **kwargs):
        """Своё окно: скруглённая карточка с заголовком и крестиком."""
        card = Backdrop(color=(0.12, 0.068, 0.044, 1), radius=26, orientation="vertical",
                        padding=(dp(12), dp(10), dp(12), dp(12)), spacing=dp(8))
        head = BoxLayout(size_hint_y=None, height=dp(40), spacing=dp(8))
        heading = Label(text=title, color=CREAM, bold=True, font_size="17sp",
                        halign="left", valign="middle", shorten=True)
        heading.bind(size=lambda obj, value: setattr(obj, "text_size", value))
        close = IconButton("close", size=(dp(36), dp(36)), pos_hint={"center_y": 0.5})
        head.add_widget(MiniOrnament("paw", pos_hint={"center_y": 0.5}))
        head.add_widget(heading)
        head.add_widget(close)
        card.add_widget(head)
        card.add_widget(content)
        content.padding = 0
        popup = ModalView(
            size_hint=size_hint, pos_hint=pos_hint or {"center_x": 0.5, "center_y": 0.5},
            background_color=(0, 0, 0, 0), **kwargs)
        popup.add_widget(card)
        popup.heading = heading
        close.bind(on_release=popup.dismiss)
        popup.opacity = 0

        def opened(*_):
            self._popups.append(popup)
            Animation(opacity=1, d=0.20, t="out_cubic").start(popup)

        def dismissed(*_):
            if popup in self._popups:
                self._popups.remove(popup)

        popup.bind(on_open=opened, on_dismiss=dismissed)
        return popup

    # -----------------------------------------------------------------
    # ЧАТЫ
    # -----------------------------------------------------------------

    def switch_chat(self, chat_id, history):
        self.stop_generation()
        self.chat_id = chat_id
        self.history = history
        self.render_chat()
        self.save_settings()

    def new_chat(self, *_):
        self.close_drawer()
        self.switch_chat(uuid.uuid4().hex, [])

    def delete_chat(self, chat_id):
        if chat_id == self.chat_id:
            self.stop_generation()
        self.saved_chats = [c for c in self.saved_chats if c["id"] != chat_id]
        if chat_id == self.chat_id:
            self.switch_chat(uuid.uuid4().hex, [])
        else:
            self.save_settings()

    def clear_chat(self, *_):
        self.close_drawer()
        if not self.history:
            return
        content = BoxLayout(orientation="vertical", padding=dp(12), spacing=dp(9))
        text = Label(text=self.t("clear_confirm"), color=CREAM, halign="center", valign="middle")
        text.bind(size=lambda obj, value: setattr(obj, "text_size", value))
        content.add_widget(text)
        row = BoxLayout(size_hint_y=None, height=dp(46), spacing=dp(8))
        yes = make_button(self.t("delete"), color=ACCENT)
        no = make_button(self.t("cancel"))
        row.add_widget(yes)
        row.add_widget(no)
        content.add_widget(row)
        popup = self.decorated_popup(self.t("clear"), content, size_hint=(0.88, 0.34))
        chat_id = self.chat_id

        def confirm(*_):
            popup.dismiss()
            self.delete_chat(chat_id)

        yes.bind(on_release=confirm)
        no.bind(on_release=popup.dismiss)
        popup.open()

    def open_chats(self, *_):
        self.close_drawer()
        if not self.saved_chats:
            self.show_text(self.t("chats"), self.t("no_chats"), 0.34)
            return
        content = BoxLayout(orientation="vertical", padding=dp(10), spacing=dp(7))
        scroll = ScrollView(do_scroll_x=False)
        items = BoxLayout(orientation="vertical", size_hint_y=None, spacing=dp(6))
        items.bind(minimum_height=items.setter("height"))
        scroll.add_widget(items)
        content.add_widget(scroll)
        content.add_widget(make_button(self.t("cancel"), lambda *_: popup.dismiss()))
        popup = self.decorated_popup(self.t("chats"), content, size_hint=(0.92, 0.75))

        def open_one(chat):
            popup.dismiss()
            self.switch_chat(chat["id"], list(chat["messages"]))

        def delete_one(button, chat, row):
            if button.text != self.t("sure"):
                button.text = self.t("sure")  # второе нажатие удаляет
                return
            self.delete_chat(chat["id"])
            items.remove_widget(row)

        for chat in list(self.saved_chats):
            row = BoxLayout(size_hint_y=None, height=dp(43), spacing=dp(6))
            open_btn = make_button(chat["title"], height=43, font_size="12sp")
            open_btn.shorten = True
            open_btn.bind(size=lambda obj, value: setattr(obj, "text_size", (value[0] - dp(14), None)))
            open_btn.bind(on_release=lambda _b, c=chat: open_one(c))
            del_btn = make_button(self.t("delete"), height=43, font_size="10sp")
            del_btn.size_hint_x = None
            del_btn.width = dp(78)
            del_btn.bind(on_release=lambda b, c=chat, r=row: delete_one(b, c, r))
            row.add_widget(open_btn)
            row.add_widget(del_btn)
            items.add_widget(row)
        popup.open()

    # -----------------------------------------------------------------
    # ИНСТРУМЕНТЫ И ИНФОРМАЦИЯ
    # -----------------------------------------------------------------

    def open_tool(self, name, depth=None, translate=False):
        """Окно инструмента: название, подсказки и запрос берутся по имени."""
        self.close_drawer()
        title_key, intro_key, hint_key, go_key, prompt_key = {
            "math": ("math", "math_intro", "math_hint", "solve", "math_prompt"),
            "thinking": ("thinking_tool", "thinking_intro", "thinking_hint",
                         "thinking_go", "thinking_prompt"),
            "coding": ("coding_tool", "coding_intro", "coding_hint", "coding_go", "coding_prompt"),
            "translate": ("translate_tool", "translate_intro", "translate_hint",
                          "translate_go", "translate_prompt"),
            "summary": ("summary_tool", "summary_intro", "summary_hint",
                        "summary_go", "summary_prompt"),
        }[name]
        content = BoxLayout(orientation="vertical", padding=dp(12), spacing=dp(9))
        content.add_widget(wrapped_label(
            text=self.t(intro_key), color=CREAM, halign="center", font_size="13sp"))
        target = None
        if translate:
            row = BoxLayout(size_hint_y=None, height=dp(40), spacing=dp(8))
            row.add_widget(Label(text=self.t("target"), color=MUTED, font_size="12sp"))
            targets = TRANSLATE_TARGETS[self.lang]
            target = ChocolateSpinner(text=targets[0 if self.lang == "en" else 1], values=targets)
            row.add_widget(target)
            content.add_widget(row)
        field = make_input(hint_text=self.t(hint_key), multiline=True)
        content.add_widget(field)
        buttons = BoxLayout(size_hint_y=None, height=dp(44), spacing=dp(8))
        go = make_button(self.t(go_key), color=ACCENT, height=44, font_size="12sp")
        cancel = make_button(self.t("cancel"), height=44, font_size="12sp")
        buttons.add_widget(go)
        buttons.add_widget(cancel)
        content.add_widget(buttons)
        # Окно прижато к верху, чтобы клавиатура его не закрывала.
        popup = self.decorated_popup(
            self.t(title_key), content, size_hint=(0.94, 0.56),
            pos_hint={"center_x": 0.5, "top": 0.98})

        def run(*_):
            value = field.text.strip()
            if not value:
                return
            prompt = self.t(prompt_key).format(
                value=value, target=target.text if target else "")
            shown = self.t(title_key) + ": " + value
            if self.submit(shown, prompt=prompt, depth=depth):
                popup.dismiss()
            elif not self.busy:
                popup.dismiss()  # нет ключа: текст переносим в поле ввода
                self.entry.text = value

        go.bind(on_release=run)
        cancel.bind(on_release=popup.dismiss)
        popup.open()

    def open_math(self, *_):
        self.open_tool("math")

    def open_deep_thinking(self, *_):
        self.open_tool("thinking", depth="deep")

    def open_coding(self, *_):
        self.open_tool("coding")

    def open_translator(self, *_):
        self.open_tool("translate", translate=True)

    def open_summary(self, *_):
        self.open_tool("summary")

    def show_text(self, title, message, height=0.8):
        self.close_drawer()
        content = BoxLayout(orientation="vertical", padding=dp(12), spacing=dp(8))
        scroll = ScrollView(do_scroll_x=False)
        scroll.add_widget(wrapped_label(text=message, color=CREAM, font_size="14sp"))
        content.add_widget(scroll)
        close = make_button(self.t("cancel"), color=ACCENT)
        content.add_widget(close)
        popup = self.decorated_popup(title, content, size_hint=(0.92, height))
        close.bind(on_release=popup.dismiss)
        popup.open()

    def open_about(self, *_):
        self.show_text(self.t("about"), self.t("about_text"))

    def open_updates(self, *_):
        self.show_text(self.t("updates"), self.t("updates_text"))


if __name__ == "__main__":
    try:
        MimiAIApp().run()
    except Exception:
        crash = traceback.format_exc()
        try:
            path = os.path.join(os.path.expanduser("~"), "mimi_ai_crash.txt")
            with open(path, "w", encoding="utf-8") as file:
                file.write(crash)
        except Exception:
            pass
        print(crash)
