import React, { useEffect, useState, useMemo, useDeferredValue, useRef } from 'react';
import {
  TrendingUp,
  Search,
  RefreshCw,
  ChevronsLeft,
  ChevronLeft,
  ChevronRight,
  ChevronsRight,
  ExternalLink,
  Calculator,
  X,
  MapPin,
  EyeOff,
  Archive,
  Clock,
  ShieldCheck,
  AlertCircle,
  History,
} from 'lucide-react';
import {
  ResponsiveContainer,
  AreaChart,
  Area,
  XAxis,
  YAxis,
  Tooltip,
  CartesianGrid,
} from 'recharts';
import { fetchAnomalies, checkListingActuality, fetchPriceHistory } from '../api';
import { AnomaliesResult, AnomalyItem, PriceHistoryPoint } from '../types';
import { formatNum } from '../utils/format';
import { runWithViewTransition } from './ViewTransition';

interface AnomaliesRadarProps {
  selectedCity: string;
  onEvaluateAnomaly?: (item: AnomalyItem) => void;
}

const PAGE_SIZE = 20;

const dateTimeFormatter = new Intl.DateTimeFormat('ru-RU', {
  day: '2-digit',
  month: '2-digit',
  year: 'numeric',
  hour: '2-digit',
  minute: '2-digit',
});

const shortDateFormatter = new Intl.DateTimeFormat('ru-RU', {
  day: '2-digit',
  month: '2-digit',
});

function formatDateTime(iso?: string | null): string {
  if (!iso) return 'Не проверялось';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return dateTimeFormatter.format(d);
}

function formatShortDate(iso?: string | null): string {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 10);
  return shortDateFormatter.format(d);
}

export const AnomaliesRadar: React.FC<AnomaliesRadarProps> = ({
  selectedCity,
  onEvaluateAnomaly,
}) => {
  const [data, setData] = useState<AnomaliesResult | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const loadId = useRef(0);

  // Filters & Pagination state
  const [minDiscount, setMinDiscount] = useState<number>(15.0);
  const [roomFilter, setRoomFilter] = useState<string>('all');
  const [hideSold, setHideSold] = useState<boolean>(true);
  const [searchQuery, setSearchQuery] = useState<string>('');
  const deferredSearchQuery = useDeferredValue(searchQuery);
  const [sortBy, setSortBy] = useState<'discount' | 'profit' | 'price'>('discount');
  const [currentPage, setCurrentPage] = useState<number>(1);
  const [selectedItem, setSelectedItem] = useState<AnomalyItem | null>(null);

  // Live Actuality Check & History state
  const [checkingActuality, setCheckingActuality] = useState<boolean>(false);
  const [actualityFeedback, setActualityFeedback] = useState<{
    type: 'active' | 'closed' | 'error';
    message: string;
  } | null>(null);
  const [loadingHistory, setLoadingHistory] = useState<boolean>(false);

  // Close Investigation Side Panel on Escape key (/web-design-guidelines)
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        runWithViewTransition('panel-toggle', () => setSelectedItem(null));
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, []);

  const loadData = async (minPct: number, city: string) => {
    const request = ++loadId.current;
    setLoading(true);
    setError(null);
    setSelectedItem(null);
    setActualityFeedback(null);
    try {
      const [activeRes, closedRes] = await Promise.all([
        fetchAnomalies(200, minPct, city, false),
        fetchAnomalies(500, minPct, city, true, true).catch(() => null),
      ]);
      if (request !== loadId.current) return;

      const byOfferId = new Map<string, AnomalyItem>();
      for (const item of activeRes.items) {
        byOfferId.set(item.offer_id, item);
      }
      if (closedRes?.items) {
        for (const item of closedRes.items) {
          if (!byOfferId.has(item.offer_id)) {
            byOfferId.set(item.offer_id, item);
          }
        }
      }

      setData({
        ...activeRes,
        active_count: activeRes.active_count ?? closedRes?.active_count,
        closed_count: activeRes.closed_count ?? closedRes?.closed_count,
        items: Array.from(byOfferId.values()),
      });
      setCurrentPage(1);
    } catch {
      if (request !== loadId.current) return;
      setData(null);
      setError('Проверьте соединение и нажмите «Обновить список».');
    } finally {
      if (request === loadId.current) setLoading(false);
    }
  };

  useEffect(() => {
    loadData(minDiscount, selectedCity);
  }, [minDiscount, selectedCity]);

  // Fetch price history on demand if selected item lacks embedded history
  useEffect(() => {
    if (!selectedItem) return;
    setActualityFeedback(null);

    if (selectedItem.price_history && selectedItem.price_history.length > 0) {
      return;
    }

    let cancelled = false;
    const offerId = selectedItem.offer_id;
    const itemCity = selectedItem.city || selectedCity;

    setLoadingHistory(true);
    fetchPriceHistory(offerId, itemCity)
      .then((res) => {
        if (cancelled || !res.history) return;
        setSelectedItem((prev) =>
          prev && prev.offer_id === offerId ? { ...prev, price_history: res.history } : prev
        );
        setData((prev) => {
          if (!prev) return prev;
          return {
            ...prev,
            items: prev.items.map((it) =>
              it.offer_id === offerId ? { ...it, price_history: res.history } : it
            ),
          };
        });
      })
      .catch(() => {
        // Price history endpoint may not have entries yet; graceful fallback handled in chart
      })
      .finally(() => {
        if (!cancelled) setLoadingHistory(false);
      });

    return () => {
      cancelled = true;
    };
  }, [selectedItem?.offer_id, selectedCity]);

  const { closedCount, activeCount, loadedClosedCount, loadedActiveCount } = useMemo(() => {
    if (!data) {
      return { closedCount: 0, activeCount: 0, loadedClosedCount: 0, loadedActiveCount: 0 };
    }
    const closedInItems = data.items.filter((i) => Boolean(i.is_closed)).length;
    const activeInItems = data.items.length - closedInItems;
    return {
      closedCount: data.closed_count ?? closedInItems,
      activeCount: data.active_count ?? activeInItems,
      loadedClosedCount: closedInItems,
      loadedActiveCount: activeInItems,
    };
  }, [data]);

  const filteredItems = useMemo(() => {
    if (!data) return [];
    let items = [...data.items];

    if (hideSold) {
      items = items.filter((item) => !item.is_closed);
    }

    if (roomFilter !== 'all') {
      const roomsNum = Number(roomFilter);
      items = items.filter((item) => (roomsNum === 4 ? item.rooms >= 4 : item.rooms === roomsNum));
    }

    if (deferredSearchQuery.trim()) {
      const q = deferredSearchQuery.toLowerCase();
      items = items.filter(
        (item) =>
          item.address.toLowerCase().includes(q) ||
          item.h3_res8.toLowerCase().includes(q) ||
          item.offer_id.toLowerCase().includes(q)
      );
    }

    items.sort((a, b) => {
      const profitA = a.predicted_price - a.actual_price;
      const profitB = b.predicted_price - b.actual_price;

      if (sortBy === 'discount') return b.undervalued_pct - a.undervalued_pct;
      if (sortBy === 'profit') return profitB - profitA;
      return a.actual_price - b.actual_price;
    });

    return items;
  }, [data, hideSold, roomFilter, deferredSearchQuery, sortBy]);

  const totalPages = Math.max(1, Math.ceil(filteredItems.length / PAGE_SIZE));
  const paginatedItems = useMemo(() => {
    const start = (currentPage - 1) * PAGE_SIZE;
    return filteredItems.slice(start, start + PAGE_SIZE);
  }, [filteredItems, currentPage]);

  const summaryMetrics = useMemo(() => {
    if (!filteredItems.length) return null;
    const avgDiscount =
      filteredItems.reduce((acc, curr) => acc + curr.undervalued_pct, 0) / filteredItems.length;

    return {
      count: filteredItems.length,
      avgDiscount,
    };
  }, [filteredItems]);

  const handleCheckActuality = async () => {
    if (!selectedItem || checkingActuality) return;
    setCheckingActuality(true);
    setActualityFeedback(null);

    const targetOfferId = selectedItem.offer_id;
    const targetCity = selectedItem.city || selectedCity;

    try {
      const res = await checkListingActuality(
        targetOfferId,
        targetCity,
        selectedItem.url,
        selectedItem.source
      );

      const wasClosed = Boolean(selectedItem.is_closed);
      const nowClosed = Boolean(res.is_closed);
      const newActualPrice =
        res.actual_price != null && res.actual_price > 0
          ? res.actual_price
          : selectedItem.actual_price;

      const updatedFields: Partial<AnomalyItem> = {
        actual_price: newActualPrice,
        price_old: res.price_old ?? selectedItem.price_old,
        price_change_pct: res.price_change_pct ?? selectedItem.price_change_pct,
        is_closed: nowClosed,
        first_seen_at: res.first_seen_at ?? selectedItem.first_seen_at,
        last_checked_at: res.last_checked_at,
        closed_at: res.closed_at ?? selectedItem.closed_at,
        days_on_market: res.days_on_market ?? selectedItem.days_on_market,
        price_history:
          res.price_history && res.price_history.length > 0
            ? res.price_history
            : selectedItem.price_history,
        undervalued_pct:
          selectedItem.predicted_price > 0 && newActualPrice > 0
            ? ((selectedItem.predicted_price - newActualPrice) / selectedItem.predicted_price) * 100
            : selectedItem.undervalued_pct,
        undervalued_rub: selectedItem.predicted_price - newActualPrice,
      };

      setSelectedItem((prev) =>
        prev && prev.offer_id === targetOfferId ? { ...prev, ...updatedFields } : prev
      );

      setData((prev) => {
        if (!prev) return prev;
        const updatedItems = prev.items.map((it) =>
          it.offer_id === targetOfferId ? { ...it, ...updatedFields } : it
        );
        const closedDelta = wasClosed === nowClosed ? 0 : nowClosed ? 1 : -1;
        return {
          ...prev,
          active_count:
            prev.active_count !== undefined
              ? Math.max(0, prev.active_count - closedDelta)
              : undefined,
          closed_count:
            prev.closed_count !== undefined
              ? Math.max(0, prev.closed_count + closedDelta)
              : undefined,
          items: updatedItems,
        };
      });

      setActualityFeedback({
        type: nowClosed ? 'closed' : 'active',
        message:
          res.message ||
          (nowClosed
            ? 'Карточка снята с публикации и перенесена в архив.'
            : res.price_changed
            ? 'Объявление активно, зафиксировано изменение цены.'
            : 'Объявление актуально и активно на площадке.'),
      });
    } catch (err: any) {
      setActualityFeedback({
        type: 'error',
        message: err.message || 'Не удалось выполнить живую проверку актуальности.',
      });
    } finally {
      setCheckingActuality(false);
    }
  };

  const priceHistoryChartData = useMemo(() => {
    if (!selectedItem) return [];
    const raw: PriceHistoryPoint[] =
      selectedItem.price_history && selectedItem.price_history.length > 0
        ? selectedItem.price_history
        : [
            {
              price: selectedItem.actual_price,
              checked_at:
                selectedItem.last_checked_at ||
                selectedItem.first_seen_at ||
                new Date().toISOString(),
              is_closed: Boolean(selectedItem.is_closed),
            },
          ];

    return [...raw]
      .sort((a, b) => new Date(a.checked_at).getTime() - new Date(b.checked_at).getTime())
      .map((pt) => ({
        dateLabel: formatShortDate(pt.checked_at),
        fullDate: formatDateTime(pt.checked_at),
        price: pt.price,
        priceMln: Number((pt.price / 1_000_000).toFixed(2)),
        is_closed: pt.is_closed,
      }));
  }, [selectedItem]);

  return (
    <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-6 space-y-5">
      {/* Header */}
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div>
          <div className="flex items-center space-x-2">
            <div className="p-2 rounded-xl bg-emerald-500/10 border border-emerald-500/20 text-emerald-500 dark:text-emerald-400">
              <TrendingUp className="w-6 h-6" />
            </div>
            <h1 className="text-2xl sm:text-3xl font-bold text-slate-900 dark:text-white tracking-tight">
              Радар отклонений
            </h1>
          </div>
          <p className="mt-2 text-slate-600 dark:text-slate-400 text-sm max-w-3xl">
            Задайте порог отклонения и откройте объявление для подробностей. Разница с оценкой — не прибыль.
          </p>
        </div>

        <button
          type="button"
          onClick={() => loadData(minDiscount, selectedCity)}
          disabled={loading}
          className="inline-flex items-center space-x-2 px-4 py-2 bg-white dark:bg-slate-800 hover:bg-slate-100 dark:hover:bg-slate-700 text-slate-800 dark:text-slate-200 rounded-xl border border-slate-200 dark:border-slate-700 transition-colors font-medium text-sm self-start disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-600"
        >
          <RefreshCw className={`w-4 h-4 ${loading ? 'animate-spin' : ''}`} />
          <span>Обновить список</span>
        </button>
      </div>

      {/* Summary KPI Cards */}
      {summaryMetrics && (
        <div className="grid grid-cols-3 gap-2 sm:gap-3">
          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-2.5 sm:p-4">
            <div className="flex items-center justify-between">
              <span className="text-[10px] sm:text-xs font-medium text-slate-500 dark:text-slate-400">
                Подходят под фильтр
              </span>
            </div>
            <p className="text-xl sm:text-2xl font-semibold text-slate-900 dark:text-white mt-1 sm:mt-2 font-mono tabular-nums">
              {summaryMetrics.count}
            </p>
            <p className="hidden sm:block text-xs text-slate-500 mt-1">
              При разнице от {minDiscount}% (
              {hideSold
                ? loadedActiveCount < activeCount
                  ? `загружено ${loadedActiveCount} из ${activeCount} активных`
                  : 'только активные'
                : `включая архив: показано ${loadedClosedCount} из ${closedCount}`}
              )
            </p>
          </div>

          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-2.5 sm:p-4">
            <div className="flex items-center justify-between">
              <span className="text-[10px] sm:text-xs font-medium text-slate-500 dark:text-slate-400">
                Средняя разница
              </span>
            </div>
            <p className="text-xl sm:text-2xl font-semibold text-emerald-700 dark:text-emerald-400 mt-1 sm:mt-2 font-mono tabular-nums">
              {summaryMetrics.avgDiscount.toFixed(1)}%
            </p>
            <p className="hidden sm:block text-xs text-slate-600 dark:text-slate-400 mt-1">цена ниже оценки среди показанных объявлений</p>
          </div>

          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-2.5 sm:p-4">
            <div className="flex items-center justify-between">
              <span className="text-[10px] sm:text-xs font-medium text-slate-500 dark:text-slate-400">
                В архиве
              </span>
            </div>
            <p className="text-xl sm:text-2xl font-semibold text-slate-900 dark:text-white mt-1 sm:mt-2 font-mono tabular-nums">
              {closedCount.toLocaleString('ru-RU')}
            </p>
            <p className="hidden sm:block text-xs text-slate-500 mt-1">карточек снято с публикации</p>
          </div>
        </div>
      )}

      {/* Filter and Search Bar (relative z-30 per /building-data-apps checklist) */}
      <div className="relative z-30 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-4 shadow-sm flex flex-wrap items-center justify-between gap-3">
        <div className="relative flex-1 min-w-[220px]">
          <Search className="w-4 h-4 absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" />
          <label htmlFor="anomaly-search" className="sr-only">
            По адресу или номеру объявления
          </label>
          <input
            id="anomaly-search"
            type="text"
            placeholder="Адрес или район…"
            value={searchQuery}
            onChange={(e) => {
              setSearchQuery(e.target.value);
              setCurrentPage(1);
            }}
            className="w-full bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 rounded-xl pl-9 pr-4 py-2 text-sm text-slate-900 dark:text-slate-200 placeholder-slate-400 dark:placeholder-slate-500 focus:outline-none focus:border-teal-500"
          />
        </div>

        {/* Hide Sold / Show Archive Toggle Pill */}
        <div
          className="flex items-center bg-slate-100 dark:bg-slate-950 p-1 rounded-xl border border-slate-200 dark:border-slate-800 text-xs"
          role="group"
          aria-label="Фильтр актуальности лотов"
        >
          <button
            type="button"
            aria-pressed={hideSold}
            title={
              loadedActiveCount < activeCount
                ? `Загружено топ-${loadedActiveCount} из ${activeCount} активных предложений`
                : undefined
            }
            onClick={() => {
              setHideSold(true);
              setCurrentPage(1);
            }}
            className={`inline-flex items-center space-x-1.5 px-3 py-1.5 rounded-lg font-semibold transition-colors ${
              hideSold
                ? 'bg-teal-700 text-white shadow-sm'
                : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white'
            }`}
          >
            <EyeOff className="w-3.5 h-3.5" />
            <span>Скрывать снятые</span>
            <span className="font-mono tabular-nums opacity-80">({activeCount})</span>
          </button>
          <button
            type="button"
            aria-pressed={!hideSold}
            title={`Архив: показано ${loadedClosedCount} из ${closedCount}`}
            onClick={() => {
              setHideSold(false);
              setCurrentPage(1);
            }}
            className={`inline-flex items-center space-x-1.5 px-3 py-1.5 rounded-lg font-semibold transition-colors ${
              !hideSold
                ? 'bg-amber-800 text-white shadow-sm'
                : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white'
            }`}
          >
            <Archive className="w-3.5 h-3.5" />
            <span>Показать архив ({closedCount})</span>
          </button>
        </div>

        <div className="flex items-center space-x-2 text-xs">
          <label
            htmlFor="filter-discount"
            className="text-slate-500 dark:text-slate-400 font-semibold whitespace-nowrap"
          >
            Цена ниже оценки минимум на:
          </label>
          <select
            id="filter-discount"
            value={minDiscount}
            onChange={(e) => setMinDiscount(Number(e.target.value))}
            className="bg-slate-50 dark:bg-slate-950 text-slate-800 dark:text-slate-200 border border-slate-200 dark:border-slate-800 rounded-xl px-3 py-2 text-xs font-semibold focus:outline-none focus:border-teal-500"
          >
            <option value={10}>&ge; 10%</option>
            <option value={15}>&ge; 15%</option>
            <option value={20}>&ge; 20%</option>
            <option value={25}>&ge; 25%</option>
            <option value={30}>&ge; 30%</option>
          </select>
        </div>

        <div className="flex items-center space-x-2 text-xs">
          <label htmlFor="filter-rooms" className="text-slate-500 dark:text-slate-400 font-semibold">
            Комнат:
          </label>
          <select
            id="filter-rooms"
            value={roomFilter}
            onChange={(e) => {
              setRoomFilter(e.target.value);
              setCurrentPage(1);
            }}
            className="bg-slate-50 dark:bg-slate-950 text-slate-800 dark:text-slate-200 border border-slate-200 dark:border-slate-800 rounded-xl px-3 py-2 text-xs font-semibold focus:outline-none focus:border-teal-500"
          >
            <option value="all">Все комнатности</option>
            <option value="0">Студия</option>
            <option value="1">1 комнатная</option>
            <option value="2">2 комнатная</option>
            <option value="3">3 комнатная</option>
            <option value="4">4+ комнатная</option>
          </select>
        </div>

        <div className="flex min-w-0 max-w-full items-center gap-2 text-xs">
          <label htmlFor="filter-sort" className="text-slate-500 dark:text-slate-400 font-semibold">
            Сортировка:
          </label>
          <select
            id="filter-sort"
            value={sortBy}
            onChange={(e) => setSortBy(e.target.value as 'discount' | 'profit' | 'price')}
            className="min-w-0 flex-1 bg-slate-50 dark:bg-slate-950 text-slate-800 dark:text-slate-200 border border-slate-200 dark:border-slate-800 rounded-xl px-3 py-2 text-xs font-semibold focus:outline-none focus:border-teal-500"
          >
            <option value="discount">По отклонению цены (%)</option>
            <option value="profit">По отклонению цены (₽)</option>
            <option value="price">По цене предложения</option>
          </select>
        </div>
      </div>

      {error && (
        <div role="alert" className="p-4 bg-rose-50 dark:bg-rose-950/50 border border-rose-200 dark:border-rose-800/80 rounded-xl text-sm text-rose-800 dark:text-rose-200">
          Не удалось обновить список. {error}
        </div>
      )}

      {/* Main Content Split: Primary Table + Conditional Investigation Side Panel (/building-data-apps) */}
      <div className="flex flex-col lg:flex-row gap-6 items-start">
        <div
          className={`w-full ${
            selectedItem ? 'lg:w-2/3' : 'lg:w-full'
          } transition-[width] duration-300 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl overflow-hidden shadow-sm`}
        >
          <div className="hidden lg:block overflow-x-auto max-h-[640px]">
            <table className="w-full text-left border-collapse text-xs">
              <thead className="sticky top-0 z-10 bg-slate-100 dark:bg-slate-950 border-b border-slate-200 dark:border-slate-800 text-slate-500 dark:text-slate-400 uppercase tracking-wider font-semibold">
                <tr>
                  <th className="py-3 px-4">Объект / Адрес</th>
                  <th className="py-3 px-4">Комнат / Площадь</th>
                  <th className="py-3 px-4 text-right">Цена в объявлении</th>
                  <th className="py-3 px-4 text-right">Оценка модели</th>
                  <th className="py-3 px-4 text-center">Цена ниже оценки</th>
                  <th className="py-3 px-4 text-right">Оценка выше цены, ₽</th>
                  <th className="py-3 px-4 text-center">Инфраструктура</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-200 dark:divide-slate-800/60 font-medium">
                {loading ? (
                  <tr>
                    <td colSpan={7} className="py-12 text-center text-slate-400">
                      <div className="inline-block w-8 h-8 border-4 border-teal-500 border-t-transparent rounded-full animate-spin mb-2" />
                      <p>Загружаем объявления…</p>
                    </td>
                  </tr>
                ) : paginatedItems.length === 0 ? (
                  <tr>
                    <td colSpan={7} className="py-12 text-center text-slate-500">
                      По заданным критериям объектов не найдено.
                      {hideSold && closedCount > 0 && (
                        <button
                          type="button"
                          onClick={() => setHideSold(false)}
                          className="ml-2 text-teal-500 hover:underline font-semibold"
                        >
                          Показать архив ({closedCount})
                        </button>
                      )}
                    </td>
                  </tr>
                ) : (
                  paginatedItems.map((item) => {
                    const profit = item.predicted_price - item.actual_price;
                    const isSelected = selectedItem?.offer_id === item.offer_id;
                    const isClosed = Boolean(item.is_closed);
                    const hasPriceChange =
                      item.price_old != null &&
                      item.price_old > 0 &&
                      item.price_old !== item.actual_price;

                    return (
                      <tr
                        key={item.offer_id}
                        onClick={() =>
                          runWithViewTransition('panel-toggle', () => setSelectedItem(item))
                        }
                        className={`cursor-pointer transition-colors ${
                          isSelected
                            ? 'bg-teal-50 dark:bg-teal-950/60 hover:bg-teal-100 dark:hover:bg-teal-950/80'
                            : isClosed
                            ? 'bg-slate-50/70 dark:bg-slate-900/40 opacity-80 hover:bg-slate-100 dark:hover:bg-slate-800/50'
                            : 'hover:bg-slate-100 dark:hover:bg-slate-800/50'
                        }`}
                      >
                        <td className="py-3.5 px-4 max-w-xs">
                          <div className="flex items-center gap-2">
                            <button
                              type="button"
                              aria-label={`Показать подробности: ${item.address || 'адрес не указан'}`}
                              aria-pressed={isSelected}
                              onClick={(event) => {
                                event.stopPropagation();
                                runWithViewTransition('panel-toggle', () => setSelectedItem(item));
                              }}
                              className="font-semibold text-left text-slate-900 dark:text-slate-100 underline-offset-2 hover:underline"
                            >
                              {item.address || 'Адрес не указан'}
                            </button>
                          </div>
                          <div className="flex flex-wrap items-center gap-1.5 mt-1">
                            {isClosed && (
                              <span className="inline-flex items-center px-1.5 py-0.5 rounded text-[10px] font-bold uppercase tracking-wide bg-rose-500/15 text-rose-600 dark:text-rose-300 border border-rose-500/30">
                                СНЯТО
                              </span>
                            )}
                            {isClosed && item.days_on_market !== undefined && (
                              <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-mono tabular-nums bg-amber-500/10 text-amber-700 dark:text-amber-300 border border-amber-500/20">
                                <Clock className="w-2.5 h-2.5" />
                                Экспозиция: {item.days_on_market} дн.
                              </span>
                            )}
                          </div>
                        </td>

                        <td className="py-3.5 px-4 text-slate-700 dark:text-slate-300 whitespace-nowrap">
                          <div className="font-bold text-slate-900 dark:text-slate-200">
                            {item.rooms === 0 ? 'Студия' : `${item.rooms}-комн.`}
                          </div>
                          <div className="text-slate-500 dark:text-slate-400 text-[11px] font-mono tabular-nums">
                            {item.area_total.toFixed(1)} м²
                          </div>
                        </td>

                        <td className="py-3.5 px-4 text-right font-mono tabular-nums font-bold text-slate-900 dark:text-slate-200 whitespace-nowrap">
                          {formatNum(item.actual_price)} ₽
                          {hasPriceChange && (
                            <div className="text-[10px] font-normal flex items-center justify-end gap-1">
                              <span className="line-through text-slate-400">
                                {formatNum(item.price_old)} ₽
                              </span>
                              {item.price_change_pct != null && (
                                <span
                                  className={
                                    item.price_change_pct < 0
                                      ? 'text-emerald-500 font-semibold'
                                      : 'text-rose-400 font-semibold'
                                  }
                                >
                                  {item.price_change_pct > 0 ? '+' : ''}
                                  {item.price_change_pct.toFixed(1)}%
                                </span>
                              )}
                            </div>
                          )}
              <div className="text-[10px] text-slate-500 font-normal">
                            {formatNum(item.actual_price / item.area_total)} ₽/м²
                          </div>
                        </td>

                        <td className="py-3.5 px-4 text-right font-mono tabular-nums font-bold text-teal-600 dark:text-teal-300 whitespace-nowrap">
                          {formatNum(item.predicted_price)} ₽
                          <div className="text-[10px] text-slate-500 font-normal">
                            {formatNum(item.predicted_price / item.area_total)} ₽/м²
                          </div>
                        </td>

                        <td className="py-3.5 px-4 text-center whitespace-nowrap">
                          <span className="inline-flex items-center px-2.5 py-1 rounded-full text-xs font-bold font-mono tabular-nums bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border border-emerald-500/30">
                            {item.undervalued_pct.toFixed(1)}%
                          </span>
                        </td>

                        <td className="py-3.5 px-4 text-right font-mono tabular-nums font-bold text-emerald-600 dark:text-emerald-400 whitespace-nowrap">
                          {profit > 0 ? '+' : profit < 0 ? '−' : ''}{formatNum(Math.abs(profit))} ₽
                        </td>

                        <td className="py-3.5 px-4 text-center whitespace-nowrap font-mono tabular-nums">
                          <div className="text-slate-700 dark:text-slate-300 font-medium">
                            {item.urban_quality_index.toFixed(0)}/100
                          </div>
                          {selectedCity !== 'saratov' && item.dist_metro_m >= 0 && (
                            <div className="text-[10px] text-slate-600 dark:text-slate-400">
                              До метро {Math.round(item.dist_metro_m)} м
                            </div>
                          )}
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>

          <div className="lg:hidden p-3 space-y-3 max-h-[640px] overflow-y-auto">
            {loading ? (
              <div className="py-10 text-center text-sm text-slate-500" role="status">Обновляем список…</div>
            ) : paginatedItems.length === 0 ? (
              <div className="py-10 text-center text-sm text-slate-500">
                По выбранным условиям объявлений нет.
                {hideSold && closedCount > 0 && (
                  <button type="button" onClick={() => setHideSold(false)} className="ml-2 font-semibold text-teal-700 dark:text-teal-300 underline underline-offset-2">Показать архив</button>
                )}
              </div>
            ) : paginatedItems.map((item) => {
              const isSelected = selectedItem?.offer_id === item.offer_id;
              return (
                <button key={item.offer_id} type="button" aria-pressed={isSelected} onClick={() => runWithViewTransition('panel-toggle', () => setSelectedItem(item))} className={`w-full text-left rounded-xl border p-3.5 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-600 ${isSelected ? 'border-teal-600 bg-teal-50 dark:bg-teal-950/40' : 'border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900'}`}>
                  <div className="flex items-start justify-between gap-3">
                    <span className="font-semibold text-sm text-slate-900 dark:text-white leading-snug">{item.address || 'Адрес не указан'}</span>
                    {item.is_closed && <span className="shrink-0 rounded-md bg-amber-100 dark:bg-amber-950/50 px-2 py-1 text-[10px] font-semibold text-amber-800 dark:text-amber-200">Снято</span>}
                  </div>
                  <span className="block mt-1 text-xs text-slate-500">{item.rooms === 0 ? 'Студия' : `${item.rooms}-комн.`} · {item.area_total.toFixed(1)} м²</span>
                  <span className="grid grid-cols-3 gap-2 mt-3">
                    <span><span className="block text-[10px] text-slate-500">Цена в объявлении</span><span className="block mt-0.5 text-xs font-semibold font-mono tabular-nums text-slate-900 dark:text-white">{formatNum(item.actual_price)} ₽</span></span>
                    <span><span className="block text-[10px] text-slate-500">Оценка модели</span><span className="block mt-0.5 text-xs font-semibold font-mono tabular-nums text-teal-800 dark:text-teal-300">{formatNum(item.predicted_price)} ₽</span></span>
                    <span><span className="block text-[10px] text-slate-500">Цена ниже оценки</span><span className="block mt-0.5 text-xs font-semibold font-mono tabular-nums text-emerald-700 dark:text-emerald-300">{item.undervalued_pct.toFixed(1)}%</span></span>
                  </span>
                </button>
              );
            })}
          </div>

          {/* Pagination Controls (Icon-only buttons per /building-data-apps) */}
          <div className="px-4 py-3 border-t border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950/60 flex items-center justify-between text-xs text-slate-500 dark:text-slate-400">
            <span className="font-mono tabular-nums">
              Показано {paginatedItems.length} из {filteredItems.length} объектов (стр. {currentPage} из{' '}
              {totalPages})
              {!hideSold && ` • Архив: показано ${loadedClosedCount} из ${closedCount}`}
            </span>

            <div className="flex items-center space-x-1">
              <button
                type="button"
                aria-label="Первая страница"
                disabled={currentPage === 1}
                onClick={() => setCurrentPage(1)}
                className="p-1.5 rounded-lg border border-slate-200 dark:border-slate-800 hover:bg-slate-200 dark:hover:bg-slate-800 disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
              >
                <ChevronsLeft className="w-4 h-4" />
              </button>
              <button
                type="button"
                aria-label="Предыдущая страница"
                disabled={currentPage === 1}
                onClick={() => setCurrentPage((p) => Math.max(1, p - 1))}
                className="p-1.5 rounded-lg border border-slate-200 dark:border-slate-800 hover:bg-slate-200 dark:hover:bg-slate-800 disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
              >
                <ChevronLeft className="w-4 h-4" />
              </button>
              <button
                type="button"
                aria-label="Следующая страница"
                disabled={currentPage === totalPages}
                onClick={() => setCurrentPage((p) => Math.min(totalPages, p + 1))}
                className="p-1.5 rounded-lg border border-slate-200 dark:border-slate-800 hover:bg-slate-200 dark:hover:bg-slate-800 disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
              >
                <ChevronRight className="w-4 h-4" />
              </button>
              <button
                type="button"
                aria-label="Последняя страница"
                disabled={currentPage === totalPages}
                onClick={() => setCurrentPage(totalPages)}
                className="p-1.5 rounded-lg border border-slate-200 dark:border-slate-800 hover:bg-slate-200 dark:hover:bg-slate-800 disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
              >
                <ChevronsRight className="w-4 h-4" />
              </button>
            </div>
          </div>
        </div>

        {/* Investigation / Details Side Panel (w-1/3) */}
        {selectedItem && (
          <div className="w-full lg:w-1/3 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-6 shadow-md space-y-5 transition-[width] duration-300">
            <div className="flex items-start justify-between pb-3 border-b border-slate-200 dark:border-slate-800">
              <div>
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="text-[10px] font-mono uppercase tracking-wider px-2 py-0.5 rounded bg-teal-500/15 text-teal-600 dark:text-teal-300">
                    Сведения об объявлении
                  </span>
                  {selectedItem.is_closed ? (
                    <span className="text-[10px] font-mono font-bold uppercase tracking-wider px-2 py-0.5 rounded bg-rose-500/15 text-rose-600 dark:text-rose-300 border border-rose-500/30">
                      СНЯТО
                    </span>
                  ) : (
                    <span className="text-[10px] font-mono font-bold uppercase tracking-wider px-2 py-0.5 rounded bg-emerald-500/15 text-emerald-600 dark:text-emerald-300 border border-emerald-500/30">
                      Активно
                    </span>
                  )}
                </div>
                <h3 className="text-base font-bold text-slate-900 dark:text-white mt-1.5">
                  {selectedItem.rooms === 0 ? 'Студия' : `${selectedItem.rooms}-комн. квартира`},{' '}
                  {selectedItem.area_total.toFixed(1)} м²
                </h3>
                <p className="text-xs text-slate-500 dark:text-slate-400 flex items-center mt-0.5">
                  <MapPin className="w-3.5 h-3.5 mr-1 text-teal-400 shrink-0" />
                  <span>{selectedItem.address}</span>
                </p>
              </div>
              <button
                type="button"
                aria-label="Закрыть панель инспекции"
                onClick={() => setSelectedItem(null)}
                className="p-1.5 rounded-lg text-slate-400 hover:text-slate-900 dark:hover:text-white hover:bg-slate-100 dark:hover:bg-slate-800"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            {/* Lifecycle Status & Live Check Block */}
            <div className="bg-slate-50 dark:bg-slate-950/70 border border-slate-200 dark:border-slate-800 rounded-xl p-3.5 text-xs space-y-2.5">
              <div className="flex items-center justify-between gap-2">
                <span className="text-slate-500 dark:text-slate-400">Статус объявления:</span>
                <span
                  className={`font-bold ${
                    selectedItem.is_closed
                      ? 'text-rose-600 dark:text-rose-400'
                      : 'text-emerald-600 dark:text-emerald-400'
                  }`}
                >
                  {selectedItem.is_closed ? 'Снято' : 'Активно'}
                </span>
              </div>

              <div className="flex items-center justify-between gap-2">
                <span className="text-slate-500 dark:text-slate-400">Последняя проверка:</span>
                <span className="font-mono tabular-nums text-slate-700 dark:text-slate-300">
                  {formatDateTime(selectedItem.last_checked_at)}
                </span>
              </div>

              {(selectedItem.is_closed || selectedItem.days_on_market !== undefined) && (
                <div className="flex items-center justify-between gap-2">
                  <span className="text-slate-500 dark:text-slate-400">
                    {selectedItem.is_closed ? 'Срок экспозиции:' : 'На рынке:'}
                  </span>
                  <span className="font-mono tabular-nums font-semibold text-amber-600 dark:text-amber-300">
                    {selectedItem.days_on_market ?? 0} дн.
                  </span>
                </div>
              )}

              <button
                type="button"
                onClick={handleCheckActuality}
                disabled={checkingActuality}
                className="w-full mt-1 py-2 px-3 rounded-lg font-semibold text-xs text-teal-700 dark:text-teal-200 bg-teal-500/10 hover:bg-teal-500/20 border border-teal-500/30 transition-colors flex items-center justify-center space-x-2 disabled:opacity-50"
              >
                {checkingActuality ? (
                  <RefreshCw className="w-3.5 h-3.5 animate-spin" />
                ) : (
                  <ShieldCheck className="w-3.5 h-3.5" />
                )}
                <span>
                  {checkingActuality ? 'Проверяем карточку...' : 'Проверить актуальность'}
                </span>
              </button>

              {actualityFeedback && (
                <div
                  className={`p-2 rounded-lg border text-[11px] flex items-start space-x-1.5 ${
                    actualityFeedback.type === 'active'
                      ? 'bg-emerald-500/10 border-emerald-500/30 text-emerald-700 dark:text-emerald-300'
                      : actualityFeedback.type === 'closed'
                      ? 'bg-amber-500/10 border-amber-500/30 text-amber-700 dark:text-amber-300'
                      : 'bg-rose-500/10 border-rose-500/30 text-rose-700 dark:text-rose-300'
                  }`}
                >
                  <AlertCircle className="w-3.5 h-3.5 shrink-0 mt-0.5" />
                  <span>{actualityFeedback.message}</span>
                </div>
              )}
            </div>

            {/* Price & Margin Stacked Blocks */}
            <div className="grid grid-cols-2 gap-3 text-xs">
              <div className="bg-slate-100 dark:bg-slate-800/80 border border-slate-200 dark:border-slate-700/70 rounded-xl p-3">
                <span className="text-slate-500 dark:text-slate-400 block">Цена в объявлении</span>
                <span className="text-base font-extrabold text-slate-900 dark:text-white font-mono tabular-nums mt-0.5 block">
                  {selectedItem.actual_price.toLocaleString('ru-RU')} ₽
                </span>
                {selectedItem.price_old != null &&
                  selectedItem.price_old > 0 &&
                  selectedItem.price_old !== selectedItem.actual_price && (
                    <span className="text-[11px] font-mono tabular-nums text-slate-400 block mt-0.5">
                      <span className="line-through">
                        {selectedItem.price_old.toLocaleString('ru-RU')} ₽
                      </span>
                      {selectedItem.price_change_pct != null && (
                        <span
                          className={`ml-1.5 font-semibold ${
                            selectedItem.price_change_pct < 0 ? 'text-emerald-500' : 'text-rose-400'
                          }`}
                        >
                          {selectedItem.price_change_pct > 0 ? '+' : ''}
                          {selectedItem.price_change_pct.toFixed(1)}%
                        </span>
                      )}
                    </span>
                  )}
              </div>
              <div className="bg-slate-100 dark:bg-slate-800/80 border border-slate-200 dark:border-slate-700/70 rounded-xl p-3">
                <span className="text-slate-500 dark:text-slate-400 block">Оценка CatBoost</span>
                <span className="text-base font-extrabold text-teal-600 dark:text-teal-300 font-mono tabular-nums mt-0.5 block">
                  {selectedItem.predicted_price.toLocaleString('ru-RU')} ₽
                </span>
              </div>
            </div>

            <div className="bg-emerald-500/10 border border-emerald-500/30 rounded-xl p-3.5 text-xs flex items-center justify-between">
              <div>
                <span className="text-emerald-700 dark:text-emerald-300 font-semibold block">
              Оценка минус цена объявления
                </span>
                <span className="text-[11px] text-slate-500 dark:text-slate-400">
                  Не подтверждает прибыль от перепродажи
                </span>
              </div>
              <span className="text-lg font-black text-emerald-600 dark:text-emerald-400 font-mono tabular-nums">
                {(selectedItem.predicted_price - selectedItem.actual_price) > 0 ? '+' : (selectedItem.predicted_price - selectedItem.actual_price) < 0 ? '−' : ''}{Math.abs(selectedItem.predicted_price - selectedItem.actual_price).toLocaleString('ru-RU')} ₽
              </span>
            </div>

            {/* Price History Mini-Chart (Recharts) */}
            <div className="bg-slate-50 dark:bg-slate-950/70 border border-slate-200 dark:border-slate-800 rounded-xl p-3.5 space-y-2">
              <div className="flex items-center justify-between text-xs">
                  <span className="font-semibold text-slate-700 dark:text-slate-200 flex items-center gap-1.5">
                  <History className="w-3.5 h-3.5 text-teal-500" />
                  <span>История цены</span>
                </span>
                <span className="text-[10px] font-mono tabular-nums text-slate-400">
                  {loadingHistory
                    ? 'Загрузка...'
                    : `${priceHistoryChartData.length} ${
                        priceHistoryChartData.length === 1 ? 'срез' : 'среза(ов)'
                      }`}
                </span>
              </div>

              <div className="h-28 w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <AreaChart
                    data={priceHistoryChartData}
                    margin={{ top: 6, right: 8, left: -12, bottom: 0 }}
                  >
                    <defs>
                      <linearGradient id="priceHistoryFill" x1="0" y1="0" x2="0" y2="1">
                        <stop offset="5%" stopColor="#155e59" stopOpacity={0.3} />
                        <stop offset="95%" stopColor="#155e59" stopOpacity={0.02} />
                      </linearGradient>
                    </defs>
                    <CartesianGrid strokeDasharray="3 3" stroke="#334155" opacity={0.25} />
                    <XAxis
                      dataKey="dateLabel"
                      tick={{ fontSize: 10, fill: '#94a3b8' }}
                      axisLine={false}
                      tickLine={false}
                    />
                    <YAxis
                      dataKey="priceMln"
                      tick={{ fontSize: 10, fill: '#94a3b8' }}
                      unit="M"
                      axisLine={false}
                      tickLine={false}
                      domain={['dataMin - 0.5', 'dataMax + 0.5']}
                    />
                    <Tooltip
                      formatter={(_value: any, _name: any, item: any) => [
                        `${Number(item?.payload?.price ?? 0).toLocaleString('ru-RU')} ₽`,
                        'Цена',
                      ]}
                      labelFormatter={(_label: any, payload: any) =>
                        payload?.[0]?.payload?.fullDate || ''
                      }
                      contentStyle={{
                        backgroundColor: '#0f172a',
                        borderColor: '#334155',
                        borderRadius: '8px',
                        color: '#f8fafc',
                        fontSize: '11px',
                      }}
                    />
                    <Area
                      type="monotone"
                      dataKey="priceMln"
                      stroke="#155e59"
                      strokeWidth={2}
                      fill="url(#priceHistoryFill)"
                      dot={{ r: 3.5, fill: '#5b9084', stroke: '#173e3a', strokeWidth: 1.5 }}
                      activeDot={{ r: 5 }}
                    />
                  </AreaChart>
                </ResponsiveContainer>
              </div>

              {priceHistoryChartData.length <= 1 && (
                <p className="text-[11px] text-slate-500 dark:text-slate-400">
                  Зафиксирован 1 ценовой срез — при дальнейших перепроверках график отразит каждое изменение.
                </p>
              )}
            </div>

            {/* Sparkline Progress Indicators */}
            <div className="space-y-3 text-xs">
              <div>
                <div className="flex justify-between mb-1">
                  <span className="text-slate-500 dark:text-slate-400">Ниже оценки модели</span>
                  <span className="font-mono tabular-nums font-bold text-emerald-500">
                    {selectedItem.undervalued_pct.toFixed(1)}%
                  </span>
                </div>
                <div className="w-full h-2 bg-slate-200 dark:bg-slate-800 rounded-full overflow-hidden">
                  <div
                    className="h-full bg-emerald-500 rounded-full"
                    style={{ width: `${Math.min(100, selectedItem.undervalued_pct * 2)}%` }}
                  />
                </div>
              </div>

              <div>
                <div className="flex justify-between mb-1">
                  <span className="text-slate-500 dark:text-slate-400">Индекс инфраструктуры Q(h)</span>
                  <span className="font-mono tabular-nums font-bold text-sky-400">
                    {selectedItem.urban_quality_index.toFixed(1)} / 100
                  </span>
                </div>
                <div className="w-full h-2 bg-slate-200 dark:bg-slate-800 rounded-full overflow-hidden">
                  <div
                    className="h-full bg-sky-500 rounded-full"
                    style={{ width: `${Math.min(100, selectedItem.urban_quality_index)}%` }}
                  />
                </div>
              </div>

              {selectedCity !== 'saratov' && selectedItem.dist_metro_m >= 0 && (
                <p className="pt-2 border-t border-slate-200 dark:border-slate-800 text-[11px] font-mono tabular-nums text-slate-600 dark:text-slate-400">
                  До метро: {Math.round(selectedItem.dist_metro_m)} м
                </p>
              )}
            </div>

            {/* Action Buttons */}
            <div className="space-y-2.5 pt-2">
              {onEvaluateAnomaly && (
                <button
                  type="button"
                  onClick={() => onEvaluateAnomaly(selectedItem)}
                  className="w-full py-2.5 px-4 rounded-xl font-semibold text-xs text-white bg-teal-700 hover:bg-teal-800 transition-colors flex items-center justify-center space-x-2 shadow-lg shadow-teal-600/25"
                >
                  <Calculator className="w-4 h-4" />
                  <span>Перенести параметры в оценку</span>
                </button>
              )}

              {selectedItem.url && (
                <a
                  href={selectedItem.url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="w-full py-2.5 px-4 rounded-xl font-semibold text-xs text-slate-700 dark:text-slate-200 bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 border border-slate-200 dark:border-slate-700 transition-colors flex items-center justify-center space-x-2"
                >
                  <ExternalLink className="w-4 h-4" />
                  <span>Открыть карточку объявления</span>
                </a>
              )}
            </div>
          </div>
        )}
      </div>
    </div>
  );
};
