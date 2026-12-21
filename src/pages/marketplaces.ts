import { button, empty, esc, icon, marketBadge, reviewRating, number, search, select } from '../components/ui.ts';
import type { ImportedPage, ImportedReview, SellerConnection, SellerMarketplace } from '../data/marketplaceApi.ts';
import { marketplaces } from '../mocks/data.ts';
import { analysis, issueEntries, predictionMarkup } from './analysis.ts';

export const importedPageSize = 12;
export const live = {
  connections: [] as SellerConnection[],
  reviews: { items: [], total: 0 } as ImportedPage,
  filters: { marketplace: '', rating: '', q: '', sentiment: '', topic: '' },
  offset: 0,
  loading: true,
  error: '',
  operating: '' as SellerMarketplace | '',
};

const date = new Intl.DateTimeFormat('ru-RU', { dateStyle: 'medium', timeZone: 'Europe/Moscow' });
const dateTime = new Intl.DateTimeFormat('ru-RU', { dateStyle: 'short', timeStyle: 'short', timeZone: 'Europe/Moscow' });

export function sourceTabs(section: 'connections' | 'reviews', liveTab: boolean) {
  const liveRoute = section === 'connections' ? 'connections' : 'reviews/imported';
  const demoRoute = section === 'connections' ? 'connections/demo' : 'reviews';
  return `<nav class="tabs source-tabs" aria-label="Источник данных">
    <a class="tab ${liveTab ? 'active' : ''}" ${liveTab ? 'aria-current="page"' : ''} href="#${liveRoute}">${section === 'connections' ? 'Кабинеты продавца' : 'Импортированные'}</a>
    <a class="tab ${liveTab ? '' : 'active'}" ${liveTab ? '' : 'aria-current="page"'} href="#${demoRoute}">Демоданные</a>
  </nav>`;
}

function requestStatus() {
  if (live.loading) return '<div class="empty-state" role="status">Загрузка…</div>';
  if (!live.error) return '';
  return `<div class="empty-state"><p role="alert">${esc(live.error)}</p>${button('Повторить', 'live-reload', 'refresh')}</div>`;
}

const permissionHint = {
  ozon: 'Укажите Client-Id и API-ключ продавца с доступом к отзывам. Для Seller API нужна подписка «Управление отзывами» или Premium Pro.',
  wb: 'Укажите персональный токен категории «Вопросы и отзывы» с правами «Только чтение».',
};

export function sellerConnectionForm(marketplace: SellerMarketplace) {
  return `<div class="modal-info">${icon('shield', 20)}<p>${permissionHint[marketplace]}</p></div>
    <form data-form="connect-seller" data-id="${marketplace}" autocomplete="off">
      ${marketplace === 'ozon' ? '<label class="form-field"><span>Client-Id</span><input name="sellerClientId" inputmode="numeric" pattern="[0-9]{1,32}" maxlength="32" required /></label>' : ''}
      <label class="form-field"><span>${marketplace === 'ozon' ? 'API-ключ' : 'API-токен'}</span><input type="password" name="sellerApiKey" autocomplete="new-password" maxlength="4096" required /></label>
      <p class="live-error" role="alert" data-connection-error hidden></p>
      <div class="form-actions"><button class="button primary" type="submit">Подключить и загрузить отзывы</button></div>
    </form>`;
}

function connectionCard(connection: SellerConnection) {
  const { marketplace: m, connected } = connection;
  const busy = connection.busy || live.operating === m;
  const attrs = `data-id="${m}" ${busy || live.operating ? 'disabled' : ''}`;
  return `<article class="panel connection-card">
    <div class="connection-top"><span class="market-avatar large market-${m}">${marketplaces[m].short}</span>
      <span class="connection-state ${connected ? 'connected' : ''}">${busy ? 'Загрузка…' : connected ? `${icon('check', 13)}Подключено` : 'Не подключено'}</span></div>
    <h2>${marketplaces[m].name}</h2><p>${m === 'ozon' ? 'Client-Id и API-ключ продавца' : 'Токен категории «Вопросы и отзывы»'}</p>
    <div class="connection-numbers"><div><strong>${connected ? number(connection.review_count) : '—'}</strong><span>загружено отзывов</span></div></div>
    <div class="connection-sync">${icon('clock', 14)}${connection.last_synced_at ? `Обновлено ${dateTime.format(new Date(connection.last_synced_at))} МСК` : 'Ожидает подключения'}</div>
    ${connection.partial ? '<p class="subtle">Импортирована часть истории.</p>' : ''}
    ${connection.sync_error ? `<p class="live-error" role="alert">${esc(connection.sync_error)}</p>` : ''}
    ${connected ? `<div class="seller-card-actions">
      ${button('Обновить отзывы', 'sync-seller', 'refresh', 'full-width', attrs)}
      <a class="text-button" href="#reviews/imported">Открыть отзывы</a>
      ${button('Отключить', 'disconnect-seller', '', 'danger-text', attrs)}
    </div>` : button('Подключить площадку', 'connect-seller', 'plus', 'primary full-width', attrs)}
  </article>`;
}

export function sellerConnectionsPage() {
  const status = requestStatus();
  return `<header class="page-heading"><div><h1>Площадки</h1><p>Подключите кабинеты продавца для чтения отзывов.</p></div></header>
    ${sourceTabs('connections', true)}
    ${status ? `<section class="panel">${status}</section>` : `<div class="connections-grid seller-connections">${live.connections.map(connectionCard).join('')}</div>
    <div class="privacy-note">${icon('shield', 23)}<div><strong>Только чтение отзывов</strong><p>Ключи хранятся в зашифрованном виде на локальном сервере Сигнала.</p></div></div>`}`;
}

function importedCard(review: ImportedReview) {
  const { text } = review;
  let body = '', cursor = 0;
  for (const [, quote] of review.analysis ? issueEntries(review.analysis, text) : []) {
    const start = text.indexOf(quote);
    if (start < 0 || start + quote.length <= cursor) continue;
    const from = Math.max(start, cursor);
    body += esc(text.slice(cursor, from)) + `<mark>${esc(text.slice(from, start + quote.length))}</mark>`;
    cursor = start + quote.length;
  }
  body += esc(text.trim() ? text.slice(cursor) : 'Оценка без текста');
  return `<article class="review-card imported-review">
    <div class="review-top"><div>${marketBadge(review.marketplace, true)}<span class="subtle">${date.format(new Date(review.published_at))}</span></div>
      ${reviewRating(review.rating)}</div>
    <div class="review-product">${review.product_name ? `${esc(review.product_name)} · ` : ''}Артикул ${esc(review.sku)}</div>
    <p class="review-text">${body}</p>
    ${review.analysis ? predictionMarkup(review.analysis, false, text) : ''}
  </article>`;
}

export function importedReviewsPage() {
  const { items, total } = live.reviews;
  const { q, marketplace, rating, sentiment, topic } = live.filters;
  const topicOptions = Object.entries(analysis.summary?.topic_names ?? {});
  const status = requestStatus();
  return `<header class="page-heading"><div><h1>Все отзывы ${status ? '' : `<span class="heading-count">${number(total)}</span>`}</h1><p>Отзывы из подключённых кабинетов продавца.</p></div>
    <div class="heading-actions">${button('Площадки', 'navigate', 'connections', '', 'data-route="connections"')}
      ${button('Анализ отзывов', 'navigate', 'sparkles', 'primary', 'data-route="analysis"')}</div></header>
    <div class="review-source-row">${sourceTabs('reviews', true)}
      ${select('mlEngine', analysis.engine, [['rubert', 'Модель · RuBERT'], ['qwen', 'Модель · Qwen3 4B']], 'Модель анализа')}
    </div><section class="panel">
    <form class="reviews-toolbar" data-form="filter-imported">
      <div class="review-search-row">${search(q, 'Найти отзыв, товар или артикул', 'importedQuery')}
        <button class="button" type="submit">Найти</button></div>
      <div class="review-filters" role="group" aria-label="Фильтры отзывов">
      ${select('importedMarketplace', marketplace, [['', 'Все площадки'], ['wb', 'Wildberries'], ['ozon', 'Ozon']], 'Площадка')}
      ${select('importedRating', rating, [['', 'Любая оценка'], ...[5, 4, 3, 2, 1].map(n => [n, `${n} из 5`] as [number, string])], 'Оценка отзыва')}
      ${select('importedSentiment', sentiment, [['', 'Любой тон'], ['negative', 'Негативный'], ['neutral', 'Нейтральный'], ['positive', 'Положительный'],
        ...(analysis.engine === 'qwen' ? [['mixed', 'Смешанный'] as [string, string]] : [])], 'Тональность текста')}
      ${select('importedTopic', topic, [['', 'Все темы'], ...topicOptions], 'Тема жалобы')}
      </div>
    </form>
    ${!status && analysis.summary?.status === 'running' ? `<p class="ml-notice">Анализ ещё идёт. ${button('Обновить', 'live-reload', 'refresh')}</p>` : ''}
    ${!status && analysis.engine === 'qwen' && analysis.summary?.pending && analysis.summary.status !== 'running'
      ? '<p class="ml-notice">Есть отзывы без разметки Qwen. Запустить обработку можно в разделе <a href="#analysis">Анализ отзывов</a>.</p>' : ''}
    ${status || (items.length ? `<div class="review-feed">${items.map(importedCard).join('')}</div>` : empty('Отзывы не найдены', q || marketplace || rating || sentiment || topic ? 'Измените фильтры или поисковый запрос.' : 'Подключите кабинет на странице «Площадки» или обновите импорт.'))}
    ${!status && total > importedPageSize ? `<div class="pagination"><span>${live.offset + 1}–${live.offset + items.length} из ${number(total)}</span><div>
      ${button('Назад', 'live-prev', '', '', live.offset <= 0 ? 'disabled' : '')}
      ${button('Далее', 'live-next', '', '', live.offset + importedPageSize >= total ? 'disabled' : '')}
    </div></div>` : ''}</section>`;
}
