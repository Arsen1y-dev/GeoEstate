'use strict';

const NAMES = {moscow:'Москва', spb:'Санкт-Петербург', saratov:'Саратов', engels:'Энгельс'};
const CITY_STATES = {awaiting_approved_feed:'Нет разрешённого канала', waiting_for_delivery:'Ожидание пакета',
  already_staged:'Повтор пакета', staged_private:'Пакет принят', no_eligible_observations:'Нет новых наблюдений',
  current:'Цикл свежий', empty_queue:'Очередь пуста', stale:'Цикл просрочен',
  paused:'Пауза', blocked:'Доступ ограничен', failed:'Ошибка цикла', unknown:'Нет замера'};
const STEP_STATES = {blocked:'Доступ ограничен', deferred_source_blocked:'Отложено из-за блока', temporary_error:'Временная ошибка',
  failed:'Ошибка', inconsistent:'Числа не согласованы', unavailable:'Выдача не открылась', stopped:'Остановлено', empty_queue:'Очередь пуста',
  no_confirmed_cards:'Ссылки из выдачи не подтверждены', deferred_source:'Отложено', skipped_locked:'Занят профиль',
  deferred_browser_cleanup:'Служба не закончила работу с браузером'};
const D = document;
const nf = new Intl.NumberFormat('ru-RU');
const decimal = new Intl.NumberFormat('ru-RU', {maximumFractionDigits:2});
const date = new Intl.DateTimeFormat('ru-RU', {month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'});
const time = new Intl.DateTimeFormat('ru-RU', {hour:'2-digit',minute:'2-digit',second:'2-digit'});
const empty = '—';
const find = id => D.getElementById(id);
const isNum = v => typeof v === 'number' && Number.isFinite(v) && v >= 0;
const num = v => isNum(v) ? nf.format(v) : empty;
const gib = v => isNum(v) ? decimal.format(v / 1073741824) + ' ГиБ' : empty;
const formattedDate = v => v && Number.isFinite(Date.parse(v)) ? date.format(new Date(v)) : empty;
function dateTag(value) {
  return formattedDate(value) === empty ? D.createTextNode(empty) : node('time', {dateTime:value, title:value}, formattedDate(value));
}
function node(tag, props, ...children) {
  const el = D.createElement(tag);
  Object.assign(el, props);
  for (const child of children) if (child != null) el.append(child);
  return el;
}
function step(n, title, value, meta, at) {
  const index = node('span', {className:'step-id'}, String(n));
  index.setAttribute('aria-hidden', 'true');
  const lines = [...meta.filter(Boolean)];
  if (at) lines.push(node('span', {className:'at'}, dateTag(at)));
  return node('li',{className:'step'},
    index,node('h3',{className:'step-title'}, title),
    node('strong',{className:'step-count'},value),
    lines.length ? node('p',{className:'step-meta'}, ...lines.flatMap((item,i)=>i?[' · ',item]:[item])) : null);
}
function reportCity(city) {
  const {queue, pipeline:p} = city;
  const mood = CITY_STATES[city.mode] ? city.mode : 'unknown';
  const badge = node('span',{className:'state'}, CITY_STATES[mood]);
  badge.dataset.state = mood;
  if (city.id==='engels') {
    const feed = city.feed || {};
    return node('article',{className:'city',id:'city-engels'},
      node('header',{className:'city-title'},node('h2',{},NAMES.engels),badge),
      node('div',{className:'balance'},
        node('strong',{className:'queue-number'},num(feed.pending_before)),
        node('span',{className:'balance-label'},'пакетов до импорта'),
        node('p',{className:'city-foot'},'Цикл импорта: ',dateTag(city.last_cycle_at))),
      node('ol',{className:'steps'},
        step(1,'Карточки из поставок',num(feed.offers),['Без исторического архива']),
        step(2,'Принято за цикл',num(feed.success),['Новые карточки']),
        step(3,'Результаты перепроверки',num(feed.checked),
          [isNum(feed.due)?'В заявке: '+num(feed.due):'По данным поставщика']),
        isNum(feed.routed)?step(4,'Разбор сохранённых карточек',num(feed.routed),
          ['Совпадений ГАР: '+num(feed.routed_gar),'Вне архива: '+num(feed.outside_archive),
           'Новых записей: '+num(feed.added_events)]):null));
  }
  const bal = node('div',{className:'balance'},
    node('strong',{className:'queue-number'},num(queue.pending_before)),
    node('span',{className:'balance-label'}, isNum(queue.pending_before)?'в очереди до сбора':'остаток не измерен'),
    node('p',{className:'city-foot'},
      'Замер: ', dateTag(queue.measured_at), queue.status==='stale'?' (устарел)':'',
      ' · Цикл: ', dateTag(city.last_cycle_at)));
  if (queue.status==='stale') bal.dataset.stale='true';
  const links = step(1,'Новые ссылки',num(p.links.new), [
    STEP_STATES[p.links.status],
    isNum(p.links.duplicates) ? 'Дубли: '+num(p.links.duplicates) : null,
    isNum(p.links.rejected) && p.links.rejected > 0 ? 'Отклонено: '+num(p.links.rejected) : null
  ],p.links.at);
  const details = step(2,'Принятые карточки',num(p.details.accepted), [
    STEP_STATES[p.details.status],
    isNum(p.details.out_of_region) ? 'Вне региона: '+num(p.details.out_of_region) : null,
    isNum(p.details.closed_skipped) && p.details.closed_skipped > 0 ? 'Сняты: '+num(p.details.closed_skipped) : null,
    isNum(p.details.errors) && p.details.errors > 0 ? 'Ошибки: '+num(p.details.errors) : null
  ],p.details.at);
  const checks = step(3,'Подтверждённая перепроверка',
    isNum(p.actuality.confirmed) ? num(p.actuality.confirmed) + ' из ' + num(p.actuality.checked) : empty,
    [STEP_STATES[p.actuality.status],
      isNum(p.actuality.unknown) && p.actuality.unknown > 0 ? 'Неясно: '+num(p.actuality.unknown) : null,
      p.actuality.last_confirmed_at && p.actuality.last_confirmed_at!==p.actuality.at
        ? node('span',{},'Последнее подтверждение: ', dateTag(p.actuality.last_confirmed_at)) : null],p.actuality.at);
  return node('article',{className:'city',id:'city-'+city.id},
    node('header',{className:'city-title'},node('h2',{},NAMES[city.id]),badge),bal,
    node('ol',{className:'steps'},links,details,checks));
}
function fact(title, primary, ...secondary) {
  return node('article',{className:'stat'},node('h3',{},title),node('p',{className:'stat-value'},primary),
    ...secondary.filter(Boolean).map(value=>node('p',{className:'stat-meta'},value)));
}
function revision(label, value) {
  return value ? node('span',{},label, ' ', node('code',{title:value},value.slice(0,12))) : label+' '+empty;
}
function renderSystem(system) {
  const {disk, memory:m, verified_backup:b, release:r} = system;
  const cgroup = isNum(m.monitor_used_bytes) ? gib(m.monitor_used_bytes) +
    (isNum(m.monitor_limit_bytes) ? ' / '+gib(m.monitor_limit_bytes) : m.monitor_limit_status==='unlimited'?' / без лимита':'') : empty;
  find('system').replaceChildren(
    fact('Диск',gib(disk.free_bytes),isNum(disk.total_bytes)?'свободно из '+gib(disk.total_bytes):'Нет замера'),
    fact('Память сервера',gib(m.available_bytes),
      isNum(m.total_bytes)?'доступно из '+gib(m.total_bytes):null,
      isNum(m.pressure_some_avg10)?'Ожидание памяти (10 с): '+decimal.format(m.pressure_some_avg10)+'%':'Ожидание памяти: нет замера'),
    fact('Память мониторинга',cgroup, 'Использовано / лимит, с файловым кэшем',
      isNum(m.monitor_file_bytes)?'Файловый кэш: '+gib(m.monitor_file_bytes):null,
      isNum(m.monitor_oom_kill)?'OOM-завершения: '+num(m.monitor_oom_kill):null),
    fact('Проверенная копия',b.status==='verified'?dateTag(b.verified_at):'Нет подтверждения',
      b.status==='verified'?'Дата проверки резервной копии':'Создание файла само по себе не считается проверкой'),
    fact('Сверенные версии',r.observed_at?dateTag(r.observed_at):'Нет подтверждения',
      revision('Сбор',r.monitoring), revision('API',r.api), revision('Дашборд',r.dashboard)));
}
let reading = false, rendered = false;
function snapshot(value) {
  if (!value || value.schema!==1 || !Array.isArray(value.cities) || value.cities.length!==Object.keys(NAMES).length ||
      !value.system || !value.source || !Number.isFinite(Date.parse(value.generated_at)) ||
      [...new Set(value.cities.map(c=>c.id))].sort().join(',')!==Object.keys(NAMES).sort().join(',')) throw Error('schema');
  const cityNodes=value.cities.map(reportCity);
  renderSystem(value.system);
  find('cities').replaceChildren(...cityNodes);
  find('city-nav').hidden=false;
  find('cycle').replaceChildren(value.source.last_cycle_at?'Последний цикл: ':'Последний цикл: нет замера',
    ...(value.source.last_cycle_at?[dateTag(value.source.last_cycle_at)]:[]),
    value.source.cycle_status==='failed'?' · Цикл с ошибкой':
      value.source.cycle_status==='paused'?' · Пауза':value.source.cycle_status==='stale'?' · Просрочен':'');
  find('fixture').hidden = !value.fixture;
  const warning=find('issue');
  warning.hidden = !value.source.source_blocked;
  warning.textContent = value.source.source_blocked
    ? 'Источник ограничил доступ. Окно ограничения до '+formattedDate(value.source.blocked_until)+'.' : '';
  find('updated').textContent = 'Сводка на '+time.format(new Date(value.generated_at));
  rendered=true;
}
async function refresh() {
  if (reading) return;
  reading = true;
  const button = find('refresh');
  button.setAttribute('aria-disabled','true');
  const controller = new AbortController();
  const timer = setTimeout(()=>controller.abort(), 4500);
  try {
    const response = await fetch('/api/status',{cache:'no-store',credentials:'same-origin',signal:controller.signal});
    if (!response.ok) throw Error('response');
    snapshot(await response.json());
  } catch {
    const warning = find('issue');
    warning.hidden = false;
    warning.textContent = rendered ? 'Свежая сводка недоступна. Ниже последний полученный снимок.' : 'Сводка недоступна. Проверьте подключение и обновите.';
    find('updated').textContent = 'Не удалось получить свежий снимок';
  } finally {
    clearTimeout(timer);
    reading = false;
    button.removeAttribute('aria-disabled');
    find('cities').setAttribute('aria-busy','false');
  }
}
find('refresh').addEventListener('click',refresh);
refresh();
setInterval(()=>{ if (!D.hidden) refresh(); }, 30_000);
