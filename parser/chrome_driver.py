"""
Инициализация Selenium WebDriver с настройками обхода антибот-детекции.
"""

from __future__ import annotations

import logging
import os
import random
from pathlib import Path
from typing import Optional, Tuple
from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from webdriver_manager.chrome import ChromeDriverManager

logger = logging.getLogger("ChromeDriver")

CHROME_BINARY_CANDIDATES: Tuple[str, ...] = (
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/usr/bin/google-chrome",
)

CHROMEDRIVER_CANDIDATES: Tuple[str, ...] = (
    "/usr/bin/chromedriver",
)


USER_AGENTS = [
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Safari/605.1.15",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36 Edg/123.0.0.0",
]


def resolve_chrome_binary() -> Optional[str]:
    """Определяет путь к бинарнику Chromium/Chrome из CHROME_BIN или системных путей Docker/Linux."""
    env_bin = (os.environ.get("CHROME_BIN") or "").strip()
    if env_bin:
        return env_bin
    for candidate in CHROME_BINARY_CANDIDATES:
        if os.path.exists(candidate):
            return candidate
    return None


def resolve_chromedriver_path() -> Optional[str]:
    """Определяет путь к chromedriver из CHROMEDRIVER_PATH или системных путей Docker/Linux."""
    env_path = (os.environ.get("CHROMEDRIVER_PATH") or "").strip()
    if env_path:
        return env_path
    for candidate in CHROMEDRIVER_CANDIDATES:
        if os.path.exists(candidate):
            return candidate
    return None


def build_chrome_options(
    headless: bool = False,
    user_agent: Optional[str] = None,
    proxy_url: Optional[str] = None,
    user_data_dir: Optional[str] = None,
    page_load_strategy: str = "eager",
) -> Options:
    """Формирует объект Options с поддержкой headless Docker (linux/arm64) и антибот-флагами."""
    options = Options()
    options.page_load_strategy = page_load_strategy

    chrome_bin = resolve_chrome_binary()
    if chrome_bin:
        options.binary_location = chrome_bin

    if headless:
        options.add_argument("--headless=new")

    if user_data_dir:
        profile_path = Path(user_data_dir).resolve()
        profile_path.mkdir(parents=True, exist_ok=True)
        options.add_argument(f"--user-data-dir={profile_path}")

    # Скрытие признаков автоматизации и стабильность в Docker/headless
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-gpu")
    options.add_argument("--disable-extensions")
    options.add_argument("--window-size=1920,1080")

    # Сетевые заголовки и локаль
    ua = user_agent or random.choice(USER_AGENTS)
    options.add_argument(f"--user-agent={ua}")
    options.add_argument("--accept-language=ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7")

    if proxy_url:
        options.add_argument(f"--proxy-server={proxy_url}")

    options.add_experimental_option("excludeSwitches", ["enable-automation"])
    options.add_experimental_option("useAutomationExtension", False)
    return options


def create_driver(
    headless: bool = False,
    user_agent: Optional[str] = None,
    proxy_url: Optional[str] = None,
    user_data_dir: Optional[str] = None,
    page_load_strategy: str = "eager",
    implicitly_wait: float = 0.0,
) -> webdriver.Chrome:
    """Создает и настраивает управляемый браузер Chrome с сохранением профиля."""
    options = build_chrome_options(
        headless=headless,
        user_agent=user_agent,
        proxy_url=proxy_url,
        user_data_dir=user_data_dir,
        page_load_strategy=page_load_strategy,
    )

    chromedriver_path = resolve_chromedriver_path()
    if chromedriver_path:
        logger.debug("Используется системный chromedriver: %s", chromedriver_path)
        service = Service(executable_path=chromedriver_path)
    else:
        service = Service(ChromeDriverManager().install())

    driver = webdriver.Chrome(service=service, options=options)

    # Маскировка webdriver в JavaScript DOM
    driver.execute_cdp_cmd(
        "Page.addScriptToEvaluateOnNewDocument",
        {
            "source": """
                Object.defineProperty(navigator, 'webdriver', {
                    get: () => undefined
                });
                Object.defineProperty(navigator, 'plugins', {
                    get: () => [1, 2, 3, 4, 5]
                });
                Object.defineProperty(navigator, 'languages', {
                    get: () => ['ru-RU', 'ru', 'en-US', 'en']
                });
            """
        },
    )

    # Предотвращение зависания на тяжелых скриптах аналитики
    driver.set_page_load_timeout(30)
    driver.set_script_timeout(30)
    driver.implicitly_wait(implicitly_wait)

    return driver
