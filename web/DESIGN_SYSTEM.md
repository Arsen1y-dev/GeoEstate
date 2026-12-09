# GeoEstate AI — Design System Rules (Figma MCP & Data App Specification)

> Актуальная пользовательская визуальная спецификация находится в [DESIGN.md](./DESIGN.md). Этот файл — прежний технический снимок компонентов и токенов; его конкретные цветовые и интерфейсные примеры могут не совпадать с текущим UI.

Данный документ фиксирует правила дизайн-системы веб-приложения **GeoEstate AI** (ВКР: *«Разработка распределенной программной системы интеллектуальной оценки и пространственного анализа рынка недвижимости на основе мультимодальных данных»*) для синхронизации с Figma через Model Context Protocol (`create_design_system_rules`) и соблюдения стандартов `/building-data-apps` и `/web-design-guidelines`.

---

## 1. Token Definitions (Токены дизайн-системы)

- **Где определены:** [`web/tailwind.config.js`](file:///Users/arseniy/Desktop/Диплом/web/tailwind.config.js), [`web/src/index.css`](file:///Users/arseniy/Desktop/Диплом/web/src/index.css), [`web/index.html`](file:///Users/arseniy/Desktop/Диплом/web/index.html).
- **Темизация (`darkMode: 'class'`):** Поддерживаются темная (основная аналитическая) и светлая темы через переключение класса `dark` на корневом элементе `<html>`.
- **Цветовые токены:**
  - **Фон страницы (Canvas):** `bg-slate-50 dark:bg-slate-950` (`#f8fafc` / `#020617`).
  - **Карточки и панели (Surface):** `bg-white dark:bg-slate-900` (`#ffffff` / `#0f172a`).
  - **Вложенные блоки и поля ввода:** `bg-slate-100 dark:bg-slate-800` (`#f1f5f9` / `#1e293b`).
  - **Границы (Borders):** `border-slate-200 dark:border-slate-800`.
  - **Акцентные и семантические цвета:**
    - Primary Brand: `indigo-600` (`#4f46e5`), `indigo-500` (`#6366f1`), `violet-600` (`#7c3aed`).
    - Positive / Investment Margin / ML Healthy: `emerald-500` (`#10b981`), `emerald-400` (`#34d399`).
    - Negative / Price Penalty / Error: `rose-500` (`#f43f5e`), `rose-400` (`#fb7185`).
    - Spatial / Infrastructure Index: `sky-400` (`#38bdf8`), `amber-400` (`#fbbf24`).
- **Типографика:**
  - **Sans (`font-sans`):** `Inter` — основной шрифт заголовков, навигации и меток.
  - **Mono (`font-mono tabular-nums`):** `JetBrains Mono` — обязательный шрифт для всех цен, площадей, процентов, координат, $Z$-score и индексов `Uber H3`.

---

## 2. Component Library (Компонентная база)

Все компоненты расположены в [`web/src/components/`](file:///Users/arseniy/Desktop/Диплом/web/src/components):
1. [`Navbar.tsx`](file:///Users/arseniy/Desktop/Диплом/web/src/components/Navbar.tsx) — липкий (`sticky top-0 z-50`) хедер с переключателем вкладок, селектором города (`Москва`, `Санкт-Петербург`, `Саратов`), переключателем темы (Dark/Light) и индикатором `/health`.
2. [`ValuationCalculator.tsx`](file:///Users/arseniy/Desktop/Диплом/web/src/components/ValuationCalculator.tsx) — интерактивный калькулятор оценки стоимости лота с пресетами районов, блоком семантических NLP-тегов и текста описания (`RuBERT`), карточкой прогноза с локализованным доверительным интервалом и водопадной диаграммой `TreeSHAP`.
3. [`H3Map.tsx`](file:///Users/arseniy/Desktop/Диплом/web/src/components/H3Map.tsx) — геопространственный атлас на базе `Leaflet` с поддержкой `H3 Resolution 8 (~460 м)` и `Resolution 9 (~170 м)`, переключателем метрик и карточкой инспекции гексагона с быстрым переходом к оценке.
4. [`AnomaliesRadar.tsx`](file:///Users/arseniy/Desktop/Диплом/web/src/components/AnomaliesRadar.tsx) — инвестиционный радар недооцененных квартир с KPI-карточками, фильтрами, пагинацией и выдвижной боковой панелью расследования лота (`Investigation Side Panel w-1/3`).
5. [`AboutThesis.tsx`](file:///Users/arseniy/Desktop/Диплом/web/src/components/AboutThesis.tsx) — паспорт ВКР, динамическая таблица сравнения моделей, графики важности мультимодальных признаков и ошибок по срезам (`Recharts`).

---

## 3. Frameworks, Icons & Styling Conventions

- **Стек:** React 19 + TypeScript 5.7 + Vite 6 + Tailwind CSS 3.4 + Leaflet 1.9 + Recharts 2.15 + Lucide React.
- **Числа и таблицы:** Все числовые значения цен и метрик используют класс `font-mono tabular-nums` и форматирование `toLocaleString('ru-RU')`.
- **Доступность (A11y):** Все контролы ввода связаны с `<label htmlFor="...">`, кнопки с иконками снабжены `aria-label` и состояниями `disabled:opacity-50`.
