/* ==========================================================================
   Дашборд воронки — Telegram Mini App.

   Чистый JS без сборки. Весь код внутри IIFE, в window ничего не кладём.
   Данные берём из четырёх эндпоинтов: /api/stats, /api/timeline, /api/users,
   /api/messages. Пользовательские строки вставляем только через textContent.
   ========================================================================== */

(function () {
  'use strict';

  /* ------------------------------------------------------------------
     Константы
     ------------------------------------------------------------------ */

  var BRAND_BG = '#0B1026';        // фирменный фон дашборда
  var LIGHT_BG = '#EFEFF4';        // запасной фон для светлой темы Telegram
  var REFRESH_MS = 15000;          // автообновление раз в 15 секунд
  var TIMELINE_DAYS = 7;
  var USERS_LIMIT = 20;
  var MIN_RELOAD_GAP_MS = 3000;    // защита от частых перезагрузок при возврате на вкладку

  // Палитра графика: линии читаемы и на тёмном, и на светлом фоне.
  var CHART_THEME = {
    dark: {
      line1: '#F5C36B', rgb1: '245, 195, 107',
      line2: '#8F8CFF', rgb2: '143, 140, 255',
      grid: 'rgba(160, 170, 225, 0.12)',
      tick: '#9098C4',
      tipBg: '#161E42', tipFg: '#E8EAF6', tipBorder: 'rgba(160, 170, 225, 0.26)',
      point: '#0B1026'
    },
    light: {
      line1: '#C58A20', rgb1: '197, 138, 32',
      line2: '#4B48D6', rgb2: '75, 72, 214',
      grid: 'rgba(11, 16, 38, 0.10)',
      tick: '#6E7699',
      tipBg: '#FFFFFF', tipFg: '#0B1026', tipBorder: 'rgba(11, 16, 38, 0.14)',
      point: '#FFFFFF'
    }
  };

  /* ------------------------------------------------------------------
     Telegram SDK
     ------------------------------------------------------------------ */

  // Объект создаётся скриптом telegram-web-app.js в ЛЮБОМ браузере,
  // поэтому признак «открыт вне Telegram» — это пустая initData, а не его отсутствие.
  var tg = (window.Telegram && window.Telegram.WebApp) ? window.Telegram.WebApp : null;

  function getInitData() {
    return (tg && typeof tg.initData === 'string') ? tg.initData : '';
  }

  function isOutsideTelegram() {
    return getInitData() === '';
  }

  /* ------------------------------------------------------------------
     Мелкие утилиты
     ------------------------------------------------------------------ */

  function $(sel) { return document.querySelector(sel); }

  function num(value) {
    return (typeof value === 'number' && isFinite(value)) ? value : 0;
  }

  function isNum(value) {
    return typeof value === 'number' && isFinite(value);
  }

  var intFormatter = (function () {
    try { return new Intl.NumberFormat('ru-RU'); } catch (e) { return null; }
  })();

  function formatInt(value) {
    if (!isNum(value)) { return '—'; }
    var rounded = Math.round(value);
    return intFormatter ? intFormatter.format(rounded) : String(rounded);
  }

  function formatPct(value) {
    if (!isNum(value)) { return '—'; }
    return value.toFixed(1).replace('.', ',') + '%';
  }

  // Среднее время до номера приходит в секундах и может быть null.
  function formatDuration(seconds) {
    if (!isNum(seconds)) { return '—'; }
    var total = Math.max(0, Math.round(seconds));
    if (total < 60) { return total + ' с'; }
    var minutes = Math.floor(total / 60);
    var rest = total % 60;
    if (minutes < 60) { return rest ? (minutes + ' мин ' + rest + ' с') : (minutes + ' мин'); }
    var hours = Math.floor(minutes / 60);
    return hours + ' ч ' + (minutes % 60) + ' мин';
  }

  function parseDate(iso) {
    if (!iso) { return null; }
    var d = new Date(iso);
    return isNaN(d.getTime()) ? null : d;
  }

  // Даты приходят в ISO с таймзоной UTC — показываем в локальном времени пользователя.
  function formatTime(iso) {
    var d = parseDate(iso);
    if (!d) { return '—'; }
    return d.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  }

  function formatShortDateTime(iso) {
    var d = parseDate(iso);
    if (!d) { return '—'; }
    return d.toLocaleString('ru-RU', {
      day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit'
    });
  }

  // "2026-01-18" — это календарный день в UTC. Разбираем строку вручную,
  // чтобы часовой пояс не сдвинул подпись на соседний день.
  function formatDayLabel(isoDate) {
    if (typeof isoDate !== 'string' || isoDate.length < 10) {
      return isoDate == null ? '' : String(isoDate);
    }
    return isoDate.slice(8, 10) + '.' + isoDate.slice(5, 7);
  }

  function share(part, total) {
    return total > 0 ? (part / total) * 100 : 0;
  }

  function clampPct(value) {
    if (!isNum(value)) { return 0; }
    return Math.max(0, Math.min(100, value));
  }

  /* ------------------------------------------------------------------
     Тема: подмешиваем themeParams Telegram, акценты оставляем фирменные
     ------------------------------------------------------------------ */

  var THEME_VARS = ['--bg', '--surface', '--surface-2', '--text', '--muted',
                    '--border', '--tg-accent', '--tg-accent-fg'];

  function setVar(name, value) {
    var root = document.documentElement;
    if (value) { root.style.setProperty(name, value); }
  }

  function clearThemeVars() {
    var root = document.documentElement;
    for (var i = 0; i < THEME_VARS.length; i++) {
      root.style.removeProperty(THEME_VARS[i]);
    }
  }

  function currentScheme() {
    if (tg && (tg.colorScheme === 'light' || tg.colorScheme === 'dark')) {
      return tg.colorScheme;
    }
    return 'dark';
  }

  function applyTheme() {
    var params = (tg && tg.themeParams) ? tg.themeParams : {};
    var scheme = currentScheme();

    document.documentElement.setAttribute('data-theme', scheme);
    clearThemeVars();

    if (scheme === 'light') {
      // Светлая тема: базу берём из Telegram, чтобы мини-апп выглядел родным.
      setVar('--bg', params.secondary_bg_color || LIGHT_BG);
      setVar('--surface', params.bg_color || '#FFFFFF');
      setVar('--surface-2', params.secondary_bg_color || '#F5F6FA');
      setVar('--text', params.text_color);
      setVar('--muted', params.hint_color);
    } else {
      // Тёмная тема: фон и карточки остаются фирменными (#0B1026),
      // из Telegram берём только цвет текста и подписей, если он пришёл.
      setVar('--text', params.text_color);
      setVar('--muted', params.hint_color);
    }

    // button_color — единственное, что забираем в акценты (кнопки «Повторить», фокус).
    setVar('--tg-accent', params.button_color);
    setVar('--tg-accent-fg', params.button_text_color);

    var headerColor = scheme === 'light'
      ? (params.secondary_bg_color || LIGHT_BG)
      : BRAND_BG;

    try { if (tg && tg.setHeaderColor) { tg.setHeaderColor(headerColor); } } catch (e) { /* старый клиент */ }
    try { if (tg && tg.setBackgroundColor) { tg.setBackgroundColor(headerColor); } } catch (e) { /* старый клиент */ }

    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) { meta.setAttribute('content', headerColor); }
  }

  /* ------------------------------------------------------------------
     HTTP: один хелпер на все запросы
     ------------------------------------------------------------------ */

  function ApiError(kind, message) {
    this.name = 'ApiError';
    this.kind = kind;               // forbidden | network | http | parse
    this.message = message;
  }
  ApiError.prototype = Object.create(Error.prototype);
  ApiError.prototype.constructor = ApiError;

  function api(path) {
    // initData уходит в каждый запрос. Вне Telegram она пустая — бэкенд в этом
    // случае рассчитывает на режим ALLOW_INSECURE_WEBAPP для localhost.
    return fetch(path, {
      method: 'GET',
      cache: 'no-store',
      headers: { 'X-Telegram-Init-Data': getInitData() }
    }).catch(function () {
      throw new ApiError('network', 'Сервер не отвечает. Проверьте, что API запущен.');
    }).then(function (response) {
      if (response.status === 403) {
        throw new ApiError('forbidden', 'Доступ только для администраторов');
      }
      if (!response.ok) {
        throw new ApiError('http', 'Сервер ответил ошибкой ' + response.status + '.');
      }
      return response.json().catch(function () {
        throw new ApiError('parse', 'Сервер вернул не JSON — проверьте адрес API.');
      });
    });
  }

  /* ------------------------------------------------------------------
     Экраны
     ------------------------------------------------------------------ */

  var views = {
    loading: $('#view-loading'),
    lock: $('#view-lock'),
    error: $('#view-error'),
    app: $('#view-app')
  };

  function setView(name) {
    Object.keys(views).forEach(function (key) {
      if (views[key]) { views[key].hidden = (key !== name); }
    });
    if (name !== 'app') { window.scrollTo(0, 0); }
  }

  var bannerEl = $('#banner');

  function showBanner(text) {
    if (!bannerEl) { return; }
    bannerEl.textContent = text;
    bannerEl.hidden = false;
  }

  function hideBanner() {
    if (!bannerEl) { return; }
    bannerEl.hidden = true;
    bannerEl.textContent = '';
  }

  /* ------------------------------------------------------------------
     Рендер: значения с подсветкой изменения
     ------------------------------------------------------------------ */

  var firstRender = true;

  function setValue(el, text) {
    if (!el) { return; }
    var next = String(text);
    if (el.textContent === next) { return; }
    var changed = !firstRender && el.textContent !== '' && el.textContent !== '—';
    el.textContent = next;
    if (changed) {
      el.classList.remove('is-bump');
      void el.offsetWidth;              // перезапуск CSS-анимации
      el.classList.add('is-bump');
    }
  }

  function setWidth(el, pct) {
    if (el) { el.style.width = clampPct(pct).toFixed(2) + '%'; }
  }

  /* ------------------------------------------------------------------
     Блок 2: KPI
     ------------------------------------------------------------------ */

  function renderKpi(stats) {
    var funnel = (stats && stats.funnel) || {};
    var today = (stats && stats.today) || {};
    var steps = Array.isArray(funnel.steps) ? funnel.steps : [];

    var started = num(funnel.started);
    var phoneShared = num(funnel.phone_shared);
    var conversion = started > 0 ? share(phoneShared, started) : null;
    var lastStep = steps.length ? steps[steps.length - 1] : null;
    var finished = lastStep ? num(lastStep.count) : 0;

    setValue($('#kpi-started'), formatInt(started));
    setValue($('#kpi-started-hint'), 'сегодня +' + formatInt(num(today.started)));

    setValue($('#kpi-phone'), formatInt(phoneShared));
    setValue($('#kpi-phone-hint'), 'сегодня +' + formatInt(num(today.phone_shared)));

    setValue($('#kpi-conv'), formatPct(conversion));
    setValue($('#kpi-conv-hint'), 'старт → телефон');

    setValue($('#kpi-finish'), formatInt(finished));
    setValue($('#kpi-finish-hint'),
      isNum(funnel.start_to_finish) ? (formatPct(funnel.start_to_finish) + ' от стартов') : 'от стартов —');

    setValue($('#chip-pending'), 'в очереди ' + formatInt(num(stats && stats.pending_jobs)));
    setValue($('#chip-blocked'), 'заблокировали бота ' + formatInt(num(funnel.blocked)));
    setValue($('#chip-avg'), 'до номера ' + formatDuration(stats ? stats.avg_seconds_to_phone : null));
  }

  /* ------------------------------------------------------------------
     Блок 3: воронка — строится динамически по stats.funnel.steps
     ------------------------------------------------------------------ */

  var funnelListEl = $('#funnel-list');
  var funnelSignature = null;   // список id шагов, по нему понимаем, надо ли пересобирать DOM
  var funnelRows = [];          // ссылки на узлы, чтобы обновлять значения без пересборки

  function buildFunnelRow(index, total) {
    var li = document.createElement('li');
    li.className = 'funnel__step';

    var head = document.createElement('div');
    head.className = 'funnel__head';

    var title = document.createElement('span');
    title.className = 'funnel__title';

    var idx = document.createElement('span');
    idx.className = 'funnel__index';
    idx.textContent = (index + 1) + '.';
    title.appendChild(idx);

    var titleText = document.createElement('span');
    title.appendChild(titleText);

    var count = document.createElement('span');
    count.className = 'funnel__count';

    var countValue = document.createElement('b');
    var pct = document.createElement('span');
    pct.className = 'funnel__pct' + (index === total - 1 ? ' funnel__pct--gold' : '');
    count.appendChild(countValue);
    count.appendChild(pct);

    head.appendChild(title);
    head.appendChild(count);

    var track = document.createElement('div');
    track.className = 'funnel__track';
    var fill = document.createElement('div');
    // Последний шаг подсвечиваем золотом — это «дошли до конца».
    fill.className = 'funnel__fill' + (index === total - 1 ? ' funnel__fill--gold' : '');
    fill.style.width = '0%';
    track.appendChild(fill);

    li.appendChild(head);
    li.appendChild(track);

    return { root: li, title: titleText, count: countValue, pct: pct, fill: fill };
  }

  function renderFunnel(stats) {
    if (!funnelListEl) { return; }

    var funnel = (stats && stats.funnel) || {};
    var steps = Array.isArray(funnel.steps) ? funnel.steps : [];

    if (!steps.length) {
      funnelListEl.replaceChildren();
      funnelSignature = null;
      funnelRows = [];
      var empty = document.createElement('li');
      empty.className = 'cell-empty';
      empty.textContent = 'Шагов воронки пока нет.';
      funnelListEl.appendChild(empty);
      setValue($('#funnel-summary'), 'сквозная —');
      return;
    }

    var signature = steps.map(function (step) { return String(step && step.id); }).join('|');

    // DOM пересобираем только когда состав шагов изменился (например, в YAML
    // добавили третье сообщение). В остальное время обновляем значения на месте —
    // так полосы плавно анимируются, а не мигают каждые 15 секунд.
    if (signature !== funnelSignature) {
      funnelRows = steps.map(function (step, i) { return buildFunnelRow(i, steps.length); });
      funnelListEl.replaceChildren.apply(
        funnelListEl,
        funnelRows.map(function (row) { return row.root; })
      );
      funnelSignature = signature;
    }

    var base = num(steps[0] && steps[0].count);   // ширину меряем от первого шага

    steps.forEach(function (step, i) {
      var row = funnelRows[i];
      if (!row) { return; }
      var count = num(step && step.count);
      row.title.textContent = (step && step.title) ? String(step.title) : String((step && step.id) || '');
      setValue(row.count, formatInt(count));
      row.pct.textContent = isNum(step && step.of_prev) ? formatPct(step.of_prev) : '—';
      row.pct.title = 'Процент от предыдущего шага';
      setWidth(row.fill, base > 0 ? share(count, base) : 0);
    });

    setValue($('#funnel-summary'), 'сквозная ' + formatPct(funnel.start_to_finish));
  }

  /* ------------------------------------------------------------------
     Блок 4: способ ввода телефона
     ------------------------------------------------------------------ */

  function renderPhoneSource(stats) {
    var source = (stats && stats.phone_source) || {};
    var errors = (stats && stats.phone_errors) || {};

    var contact = num(source.contact);
    var manual = num(source.manual);
    var total = contact + manual;

    setValue($('#src-contact'), formatInt(contact));
    setValue($('#src-manual'), formatInt(manual));
    setValue($('#src-contact-pct'), total > 0 ? formatPct(share(contact, total)) : '—');
    setValue($('#src-manual-pct'), total > 0 ? formatPct(share(manual, total)) : '—');
    setWidth($('#src-contact-bar'), share(contact, total));
    setWidth($('#src-manual-bar'), share(manual, total));

    setValue($('#source-summary'),
      'вручную ' + (isNum(source.manual_share) ? formatPct(source.manual_share)
                                               : (total > 0 ? formatPct(share(manual, total)) : '—')));

    setValue($('#err-attempts'), formatInt(num(errors.invalid_attempts)));
    setValue($('#err-users'), formatInt(num(errors.users_with_errors)));
    setValue($('#err-gaveup'), formatInt(num(errors.gave_up_after_error)));
  }

  /* ------------------------------------------------------------------
     Блок 5: график по дням (Chart.js)
     ------------------------------------------------------------------ */

  var chart = null;
  var lastTimeline = [];

  function areaGradient(ctx, area, rgb) {
    if (!area) { return 'rgba(0, 0, 0, 0)'; }
    var gradient = ctx.createLinearGradient(0, area.top, 0, area.bottom);
    gradient.addColorStop(0, 'rgba(' + rgb + ', 0.30)');
    gradient.addColorStop(1, 'rgba(' + rgb + ', 0)');
    return gradient;
  }

  function chartAvailable() {
    return typeof window.Chart !== 'undefined';
  }

  function createChart(labels, started, phones) {
    var canvas = $('#chart-timeline');
    if (!canvas) { return; }
    var palette = CHART_THEME[currentScheme()] || CHART_THEME.dark;
    var reduceMotion = window.matchMedia
      && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    chart = new window.Chart(canvas.getContext('2d'), {
      type: 'line',
      data: {
        labels: labels,
        datasets: [
          {
            label: 'Стартов',
            data: started,
            borderColor: palette.line1,
            backgroundColor: function (c) {
              return areaGradient(c.chart.ctx, c.chart.chartArea, palette.rgb1);
            },
            fill: true,
            tension: 0.35,
            borderWidth: 2,
            pointRadius: 3,
            pointHoverRadius: 5,
            pointBackgroundColor: palette.point,
            pointBorderColor: palette.line1,
            pointBorderWidth: 2
          },
          {
            label: 'Телефоны',
            data: phones,
            borderColor: palette.line2,
            backgroundColor: function (c) {
              return areaGradient(c.chart.ctx, c.chart.chartArea, palette.rgb2);
            },
            fill: true,
            tension: 0.35,
            borderWidth: 2,
            pointRadius: 3,
            pointHoverRadius: 5,
            pointBackgroundColor: palette.point,
            pointBorderColor: palette.line2,
            pointBorderWidth: 2
          }
        ]
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: reduceMotion ? false : { duration: 450 },
        interaction: { mode: 'index', intersect: false },
        plugins: {
          legend: {
            position: 'bottom',
            labels: {
              color: palette.tick,
              usePointStyle: true,
              pointStyle: 'circle',
              boxWidth: 8,
              boxHeight: 8,
              padding: 16,
              font: { size: 12 }
            }
          },
          tooltip: {
            backgroundColor: palette.tipBg,
            titleColor: palette.tipFg,
            bodyColor: palette.tipFg,
            borderColor: palette.tipBorder,
            borderWidth: 1,
            cornerRadius: 10,
            padding: 10,
            displayColors: true,
            usePointStyle: true
          }
        },
        scales: {
          x: {
            grid: { display: false },
            border: { color: palette.grid },
            ticks: { color: palette.tick, font: { size: 11 }, maxRotation: 0, autoSkipPadding: 10 }
          },
          y: {
            beginAtZero: true,
            grid: { color: palette.grid },
            border: { display: false },
            ticks: { color: palette.tick, font: { size: 11 }, precision: 0, maxTicksLimit: 5 }
          }
        }
      }
    });
  }

  function renderTimeline(rows) {
    lastTimeline = Array.isArray(rows) ? rows : [];

    var fallback = $('#chart-fallback');
    if (!chartAvailable()) {
      if (fallback) { fallback.hidden = false; }
      var box = document.querySelector('.chart-box');
      if (box) { box.hidden = true; }
      return;
    }
    if (fallback) { fallback.hidden = true; }

    var labels = lastTimeline.map(function (r) { return formatDayLabel(r && r.date); });
    var started = lastTimeline.map(function (r) { return num(r && r.started); });
    var phones = lastTimeline.map(function (r) { return num(r && r.phone_shared); });

    if (!chart) {
      createChart(labels, started, phones);
      return;
    }

    // Обновляем данные существующего графика, а не пересоздаём его каждые 15 секунд.
    chart.data.labels = labels;
    chart.data.datasets[0].data = started;
    chart.data.datasets[1].data = phones;
    chart.update('none');
  }

  function rebuildChart() {
    if (chart) { chart.destroy(); chart = null; }
    renderTimeline(lastTimeline);
  }

  /* ------------------------------------------------------------------
     Блок 6: статусы рассылок
     ------------------------------------------------------------------ */

  function numCell(value, kind) {
    var td = document.createElement('td');
    td.className = 'num ' + (num(value) > 0 ? kind : 'n-zero');
    td.textContent = formatInt(num(value));
    return td;
  }

  function emptyRow(colspan, text) {
    var tr = document.createElement('tr');
    var td = document.createElement('td');
    td.className = 'cell-empty';
    td.colSpan = colspan;
    td.textContent = text;
    tr.appendChild(td);
    return tr;
  }

  function renderMessages(rows) {
    var body = $('#messages-body');
    if (!body) { return; }
    var list = Array.isArray(rows) ? rows : [];

    if (!list.length) {
      body.replaceChildren(emptyRow(6, 'Рассылок пока не было.'));
      return;
    }

    var nodes = list.map(function (item) {
      var tr = document.createElement('tr');

      var idCell = document.createElement('td');
      idCell.className = 'mono';
      idCell.textContent = (item && item.message_id) ? String(item.message_id) : '—';

      var titleCell = document.createElement('td');
      titleCell.textContent = (item && item.title) ? String(item.title) : '—';

      tr.appendChild(idCell);
      tr.appendChild(titleCell);
      tr.appendChild(numCell(item && item.sent, 'n-ok'));
      tr.appendChild(numCell(item && item.pending, 'n-warn'));
      tr.appendChild(numCell(item && item.failed, 'n-danger'));
      tr.appendChild(numCell(item && item.blocked, 'n-warn'));
      return tr;
    });

    body.replaceChildren.apply(body, nodes);
  }

  /* ------------------------------------------------------------------
     Блок 7: последние пользователи
     ------------------------------------------------------------------ */

  function sourceLabel(source) {
    if (source === 'contact') { return '📱 кнопкой'; }
    if (source === 'manual') { return '⌨️ вручную'; }
    return '—';
  }

  function renderUsers(rows) {
    var body = $('#users-body');
    if (!body) { return; }
    var list = Array.isArray(rows) ? rows : [];

    if (!list.length) {
      body.replaceChildren(emptyRow(6, 'Пользователей пока нет — нажмите /start в боте.'));
      return;
    }

    var nodes = list.map(function (user) {
      var tr = document.createElement('tr');

      // Имя и username — реальные строки из Telegram, вставляем только текстом.
      var nameCell = document.createElement('td');
      nameCell.className = 'cell-name';
      nameCell.textContent = (user && user.first_name) ? String(user.first_name) : 'Без имени';

      var userCell = document.createElement('td');
      userCell.className = 'cell-username';
      userCell.textContent = (user && user.username) ? ('@' + String(user.username)) : '—';

      var phoneCell = document.createElement('td');
      phoneCell.className = 'mono';
      phoneCell.textContent = (user && user.phone) ? String(user.phone) : '—';

      var sourceCell = document.createElement('td');
      sourceCell.textContent = sourceLabel(user && user.phone_source);

      var startedCell = document.createElement('td');
      startedCell.textContent = formatShortDateTime(user && user.started_at);

      var finishedCell = document.createElement('td');
      finishedCell.className = 'num';
      var finished = !!(user && user.finished);
      finishedCell.textContent = finished ? '✅' : '·';
      finishedCell.title = finished ? 'Получил все сообщения воронки' : 'Воронка ещё не дошла до конца';

      tr.appendChild(nameCell);
      tr.appendChild(userCell);
      tr.appendChild(phoneCell);
      tr.appendChild(sourceCell);
      tr.appendChild(startedCell);
      tr.appendChild(finishedCell);
      return tr;
    });

    body.replaceChildren.apply(body, nodes);
  }

  /* ------------------------------------------------------------------
     Загрузка данных
     ------------------------------------------------------------------ */

  var refreshBtn = $('#btn-refresh');
  var timerId = null;
  var loading = false;
  var hasData = false;
  var lastLoadAt = 0;

  function setBusy(busy) {
    if (!refreshBtn) { return; }
    refreshBtn.disabled = busy;
    refreshBtn.classList.toggle('is-busy', busy);
  }

  function renderAll(stats, timeline, users, messages) {
    renderKpi(stats);
    renderFunnel(stats);
    renderPhoneSource(stats);
    renderTimeline(timeline);
    renderMessages(messages);
    renderUsers(users);
    setValue($('#updated-at'), 'обновлено ' + formatTime(stats && stats.generated_at));
    firstRender = false;
  }

  function loadAll() {
    if (loading) { return Promise.resolve(); }
    loading = true;
    lastLoadAt = Date.now();
    setBusy(true);

    return Promise.all([
      api('/api/stats'),
      api('/api/timeline?days=' + TIMELINE_DAYS),
      api('/api/users?limit=' + USERS_LIMIT),
      api('/api/messages')
    ]).then(function (result) {
      renderAll(result[0], result[1], result[2], result[3]);
      hasData = true;
      hideBanner();
      setView('app');
    }).catch(function (error) {
      var kind = error && error.kind ? error.kind : 'network';
      var message = (error && error.message) ? error.message : 'Неизвестная ошибка.';

      if (kind === 'forbidden') {
        // 403 от любого запроса — отдельный экран, весь контент прячем.
        // Причину (нет initData или tg_id не в ADMIN_IDS) не показываем:
        // подсказывать чужому, как получить доступ, незачем.
        stopAuto();
        hasData = false;
        setView('lock');
        return;
      }
      if (!hasData) {
        setValue($('#error-text'), message);
        setView('error');
      } else {
        // Данные уже есть — не рушим дашборд, показываем аккуратную плашку.
        showBanner(message + ' Повторим автоматически через 15 секунд.');
      }
    }).then(function () {
      loading = false;
      setBusy(false);
    });
  }

  function startAuto() {
    stopAuto();
    timerId = window.setInterval(function () {
      // При скрытой вкладке тик пропускаем, чтобы не жечь запросы.
      if (document.hidden) { return; }
      loadAll();
    }, REFRESH_MS);
  }

  function stopAuto() {
    if (timerId !== null) {
      window.clearInterval(timerId);
      timerId = null;
    }
  }

  /* ------------------------------------------------------------------
     Старт
     ------------------------------------------------------------------ */

  function bindEvents() {
    if (refreshBtn) {
      refreshBtn.addEventListener('click', function () {
        try {
          if (tg && tg.HapticFeedback && tg.HapticFeedback.impactOccurred) {
            tg.HapticFeedback.impactOccurred('light');
          }
        } catch (e) { /* тактильная отдача не критична */ }
        loadAll();
      });
    }

    var retryBtn = $('#btn-retry');
    if (retryBtn) {
      retryBtn.addEventListener('click', function () {
        setView(hasData ? 'app' : 'loading');
        loadAll();
      });
    }

    document.addEventListener('visibilitychange', function () {
      if (document.hidden || !timerId) { return; }
      if (Date.now() - lastLoadAt > MIN_RELOAD_GAP_MS) { loadAll(); }
    });

    if (tg && tg.onEvent) {
      tg.onEvent('themeChanged', function () {
        applyTheme();
        rebuildChart();
      });
    }
  }

  function init() {
    if (tg) {
      try { tg.ready(); } catch (e) { /* вне Telegram метода может не быть */ }
      try { tg.expand(); } catch (e) { /* --- */ }
      // Свайп вниз внутри дашборда не должен закрывать мини-апп (Bot API 7.7+).
      try { if (tg.disableVerticalSwipes) { tg.disableVerticalSwipes(); } } catch (e) { /* --- */ }
    }

    applyTheme();

    var badge = $('#badge-insecure');
    if (badge && isOutsideTelegram()) { badge.hidden = false; }

    bindEvents();
    setView('loading');

    loadAll().then(function () {
      if (hasData) { startAuto(); }
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
