"""
Модуль отправки уведомлений в Telegram через Bot API (без внешних зависимостей).
Оповещает о необходимости ручного прохождения капчи (с приложением скриншота окна браузера),
подтверждении прохождения капчи и завершении этапа сбора данных.

Конфигурация через переменные окружения или файл `.env` в корне проекта:
    TELEGRAM_BOT_TOKEN=123456:ABC-DEF...
    TELEGRAM_CHAT_ID=123456789

CLI-утилиты:
    .venv/bin/python -m parser.telegram_notifier --get-chat-id
    .venv/bin/python -m parser.telegram_notifier --test
"""

from __future__ import annotations

import argparse
import html
import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Dict, Optional, Tuple

logger = logging.getLogger("TelegramNotifier")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ENV_FILE = PROJECT_ROOT / ".env"


def _load_dotenv_file(env_path: Path = DEFAULT_ENV_FILE) -> Dict[str, str]:
    """Читает пары KEY=VALUE из `.env` без внешних зависимостей."""
    values: Dict[str, str] = {}
    if not env_path.exists():
        return values
    try:
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key:
                values[key] = val
    except Exception as e:
        logger.debug(f"Не удалось прочитать {env_path}: {e}")
    return values


class TelegramNotifier:
    """Лёгкий клиент Telegram Bot API на стандартной библиотеке Python (`urllib.request`)."""

    def __init__(
        self,
        bot_token: Optional[str] = None,
        chat_id: Optional[str] = None,
        env_path: Path = DEFAULT_ENV_FILE,
        timeout: float = 10.0,
    ) -> None:
        dotenv = _load_dotenv_file(env_path)
        self.bot_token: str = (
            bot_token
            or os.environ.get("TELEGRAM_BOT_TOKEN")
            or dotenv.get("TELEGRAM_BOT_TOKEN")
            or ""
        ).strip()
        self.chat_id: str = (
            chat_id
            or os.environ.get("TELEGRAM_CHAT_ID")
            or dotenv.get("TELEGRAM_CHAT_ID")
            or ""
        ).strip()
        self.timeout = timeout
        self._warned_disabled = False

    @property
    def enabled(self) -> bool:
        """Возвращает True, если заданы и токен бота, и chat_id получателя."""
        return bool(self.bot_token and self.chat_id)

    def _api_url(self, method: str) -> str:
        return f"https://api.telegram.org/bot{self.bot_token}/{method}"

    def _log_disabled_once(self) -> None:
        if not self._warned_disabled:
            logger.debug(
                "TelegramNotifier отключен (не заданы TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID в окружении или .env)."
            )
            self._warned_disabled = True

    def send_message(self, text: str, parse_mode: str = "HTML") -> bool:
        """Отправляет текстовое сообщение в Telegram. Ошибки логирует, но не прерывает парсер."""
        if not self.enabled:
            self._log_disabled_once()
            return False

        payload = urllib.parse.urlencode(
            {
                "chat_id": self.chat_id,
                "text": text,
                "parse_mode": parse_mode,
                "disable_web_page_preview": "true",
            }
        ).encode("utf-8")

        req = urllib.request.Request(self._api_url("sendMessage"), data=payload, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
                if data.get("ok"):
                    return True
                logger.warning(f"Telegram API вернул ok=False: {data}")
                return False
        except Exception as e:
            logger.warning(f"Не удалось отправить Telegram-уведомление: {e}")
            return False

    @staticmethod
    def _build_multipart_photo(
        chat_id: str,
        caption: str,
        photo_bytes: bytes,
        parse_mode: str = "HTML",
        filename: str = "captcha.png",
    ) -> Tuple[bytes, str]:
        """Собирает multipart/form-data тело для Telegram `sendPhoto`."""
        boundary = f"----AgyTgBoundary{uuid.uuid4().hex}"
        crlf = b"\r\n"
        parts = []

        fields = {
            "chat_id": chat_id,
            "caption": caption[:1024],
            "parse_mode": parse_mode,
        }
        for name, value in fields.items():
            parts.append(f"--{boundary}".encode("utf-8"))
            parts.append(f'Content-Disposition: form-data; name="{name}"'.encode("utf-8"))
            parts.append(b"")
            parts.append(value.encode("utf-8"))

        parts.append(f"--{boundary}".encode("utf-8"))
        parts.append(
            f'Content-Disposition: form-data; name="photo"; filename="{filename}"'.encode("utf-8")
        )
        parts.append(b"Content-Type: image/png")
        parts.append(b"")
        parts.append(photo_bytes)
        parts.append(f"--{boundary}--".encode("utf-8"))
        parts.append(b"")

        body = crlf.join(parts)
        content_type = f"multipart/form-data; boundary={boundary}"
        return body, content_type

    def send_photo(self, photo_bytes: bytes, caption: str, parse_mode: str = "HTML") -> bool:
        """Отправляет PNG-скриншот с подписью; при сбое делает фоллбэк на текстовое сообщение."""
        if not self.enabled:
            self._log_disabled_once()
            return False

        body, content_type = self._build_multipart_photo(
            chat_id=self.chat_id,
            caption=caption,
            photo_bytes=photo_bytes,
            parse_mode=parse_mode,
        )
        req = urllib.request.Request(
            self._api_url("sendPhoto"),
            data=body,
            headers={"Content-Type": content_type},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=max(self.timeout, 15.0)) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
                if data.get("ok"):
                    return True
                logger.warning(f"Telegram sendPhoto вернул ok=False: {data}")
        except Exception as e:
            logger.warning(f"Ошибка sendPhoto в Telegram ({e}), пробую sendMessage...")

        return self.send_message(caption, parse_mode=parse_mode)

    def notify_captcha(
        self,
        city: str,
        source: str,
        url: str,
        timeout_sec: int = 300,
        headless: bool = False,
        driver=None,
    ) -> bool:
        """Отправляет алерт о появлении капчи / блокировки (+ скриншот браузера, если передан driver)."""
        if not self.enabled:
            self._log_disabled_once()
            return False

        safe_city = html.escape(str(city))
        safe_source = html.escape(str(source).upper())
        safe_url = html.escape(str(url))

        if headless:
            text = (
                f"⛔ <b>Капча / блокировка в headless-режиме</b>\n"
                f"🏙 Город: <b>{safe_city}</b>\n"
                f"🌐 Площадка: <b>{safe_source}</b>\n"
                f"🔗 URL: <code>{safe_url}</code>\n"
                f"📌 Сбор остановлен с сохранением чекпоинта."
            )
        else:
            text = (
                f"⚠️ <b>Нужно пройти капчу!</b>\n"
                f"🏙 Город: <b>{safe_city}</b>\n"
                f"🌐 Площадка: <b>{safe_source}</b>\n"
                f"⏳ Ожидание в окне Chrome: <b>{timeout_sec} сек</b>\n"
                f"🔗 URL: <code>{safe_url}</code>"
            )

        if driver is not None:
            try:
                png_bytes = driver.get_screenshot_as_png()
                if png_bytes:
                    return self.send_photo(png_bytes, caption=text)
            except Exception as e:
                logger.debug(f"Не удалось снять скриншот для Telegram-уведомления: {e}")

        return self.send_message(text)

    def notify_captcha_resolved(self, city: str, source: str) -> bool:
        """Уведомляет, что капча успешно пройдена и сбор продолжился."""
        return self.send_message(
            f"✅ <b>Капча пройдена!</b>\n"
            f"🏙 Город: <b>{html.escape(str(city))}</b> | 🌐 Площадка: <b>{html.escape(str(source).upper())}</b>\n"
            f"▶️ Сбор продолжается."
        )

    def notify_finished(self, city: str, source: str, summary: str) -> bool:
        """Отправляет краткую сводку о завершении или остановке парсера."""
        return self.send_message(
            f"🏁 <b>Этап парсинга завершён</b>\n"
            f"🏙 Город: <b>{html.escape(str(city))}</b> | 🌐 Источник: <b>{html.escape(str(source))}</b>\n"
            f"📊 {html.escape(summary)}"
        )

    def fetch_recent_chat_ids(self) -> list[Tuple[str, str]]:
        """Возвращает список (chat_id, описание) из последних входящих сообщений бота (`getUpdates`)."""
        if not self.bot_token:
            raise ValueError("Не задан TELEGRAM_BOT_TOKEN (в окружении или .env).")
        req = urllib.request.Request(self._api_url("getUpdates"), method="GET")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        if not data.get("ok"):
            raise RuntimeError(f"Telegram getUpdates ошибка: {data}")
        found: Dict[str, str] = {}
        for upd in data.get("result") or []:
            msg = upd.get("message") or upd.get("edited_message") or upd.get("channel_post") or {}
            chat = msg.get("chat") or {}
            cid = chat.get("id")
            if cid is not None:
                label = chat.get("username") or chat.get("title") or chat.get("first_name") or "chat"
                found[str(cid)] = str(label)
        return list(found.items())


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    parser = argparse.ArgumentParser(description="Проверка и настройка Telegram-уведомлений парсера")
    parser.add_argument("--get-chat-id", action="store_true", help="Показать chat_id из последних сообщений боту")
    parser.add_argument("--test", action="store_true", help="Отправить тестовое сообщение в Telegram")
    parser.add_argument("--message", type=str, default=None, help="Отправить произвольный текст")
    args = parser.parse_args()

    notifier = TelegramNotifier()

    if args.get_chat_id:
        chats = notifier.fetch_recent_chat_ids()
        if not chats:
            print("Сообщений боту пока не найдено. Отправьте боту /start в Telegram и повторите команду.")
        else:
            print("Найденные chat_id:")
            for cid, label in chats:
                print(f"  TELEGRAM_CHAT_ID={cid}  ({label})")
        return

    if args.test or args.message:
        if not notifier.enabled:
            print("Ошибка: задайте TELEGRAM_BOT_TOKEN и TELEGRAM_CHAT_ID в .env или переменных окружения.")
            raise SystemExit(1)
        msg = args.message or "🔔 Тестовое уведомление от парсера ВКР: связь с Telegram-ботом работает!"
        ok = notifier.send_message(msg)
        print("Отправлено успешно!" if ok else "Ошибка отправки — проверьте токен и chat_id.")
        raise SystemExit(0 if ok else 1)

    parser.print_help()


if __name__ == "__main__":
    main()
