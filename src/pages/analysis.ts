import { button, esc, icon, number, select } from '../components/ui.ts';
import type { AnalysisSummary, Prediction, Sentiment } from '../data/marketplaceApi.ts';

export const analysis = {
  marketplace: '',
  summary: null as AnalysisSummary | null,
  text: '',
  result: null as Prediction | null,
  testing: false,
  error: '',
};

const toneNames = { negative: 'Негативный', neutral: 'Нейтральный', positive: 'Положительный' };
const examples = [
  ['Качество', 'Ужасный товар. Перестал работать через день.'],
  ['Доставка', 'Доставили на пять дней позже обещанного срока.'],
  ['Смешанный отзыв', 'Отличная кружка, но течёт из-под крышки.'],
];

export function issueEntries(result: Prediction, text: string) {
  const issues = result.issues ?? (result.topic && result.evidence ? { [result.topic]: result.evidence } : {});
  return Object.entries(issues).sort(([, a], [, b]) => text.indexOf(a) - text.indexOf(b));
}

export function previewCount() {
  const length = Array.from(analysis.text.trim()).length;
  const limit = analysis.summary?.preview_limit ?? 20_000;
  return length > limit ? `Сократите текст на ${number(length - limit)} симв.` : `${number(length)} / ${number(limit)}`;
}

export function predictionMarkup(result: Prediction, preview = false, text = analysis.text) {
  const entries = issueEntries(result, text);
  const tag = (key: string) => `<span class="ml-topic">${esc(analysis.summary?.topic_names[key] ?? key)}</span>`;
  return `<div class="ml-result">
    <div class="ml-tags"><span class="ml-tone ${result.sentiment}">${toneNames[result.sentiment]} тон</span>
      ${preview ? '' : entries.map(([key]) => tag(key)).join('')}
      <span class="subtle">Уверенность в тоне · ${Math.round(result.score * 100)}%</span>
      ${preview && !entries.length ? '<span class="subtle">Явная тема жалобы не найдена</span>' : ''}
    </div>
    ${preview ? entries.map(([key, quote]) =>
      `<blockquote>${tag(key)}<span>${esc(quote)}</span></blockquote>`).join('') : ''}
    ${result.truncated ? '<p class="subtle">Длинный отзыв обработан частично.</p>' : ''}
  </div>`;
}

function modelStatus(s: AnalysisSummary) {
  if (s.status === 'ready') return '<span class="ml-ready">Модели готовы</span>';
  if (s.status === 'running') return `<span role="status">${s.model_loaded
    ? `Обработано ${number(s.analyzed)} из ${number(s.total - s.skipped)} текстов в выборке`
    : 'Загружаем модели…'}</span>`;
  return `<div role="alert">${s.status === 'error' ? 'Анализ остановлен.' : 'Модели не установлены.'}
    ${s.model_loaded ? 'Попробуйте продолжить обработку.' : 'Выполните <code>npm run setup:ml</code> в папке проекта.'}
    ${button('Повторить', 'ml-retry', 'refresh')}</div>`;
}

function testPanel(s: AnalysisSummary) {
  const disabled = !s.model_loaded || analysis.testing ? 'disabled' : '';
  return `<section class="panel ml-panel">
    <h2>Проверить отзыв</h2>
    <p>Вставьте свой текст или выберите пример. Проверка не сохраняется в базе.</p>
    <form data-form="ml-preview">
      <textarea name="mlText" aria-label="Текст отзыва" aria-describedby="ml-count" required rows="5"
        placeholder="Что написал покупатель?" ${analysis.testing ? 'readonly' : ''}>${esc(analysis.text)}</textarea>
      <div class="ml-actions"><div><span class="subtle" id="ml-count">${previewCount()}</span>${examples.map(([label, text]) =>
        `<button type="button" class="ml-example" data-action="ml-example" data-value="${esc(text)}" ${disabled}>${label}</button>`).join('')}</div>
        <button type="submit" class="button primary" ${disabled}>${icon('sparkles', 16)}${analysis.testing ? 'Анализируем…' : 'Проанализировать'}</button>
      </div>
    </form>
    <div id="ml-output" aria-live="polite">${analysis.error ? `<p class="live-error">${esc(analysis.error)}</p>` :
      analysis.result ? predictionMarkup(analysis.result, true) : ''}</div>
  </section>`;
}

function distribution(name: string, count: number, total: number, type: 'sentiment' | 'topic', key: string) {
  const width = total ? count / total * 100 : 0;
  return `<button class="ml-row" data-action="ml-reviews" data-key="${type}" data-value="${esc(key)}" ${count ? '' : 'disabled'}>
    <span>${esc(name)}</span><strong>${number(count)}</strong>${icon('right', 14)}
    <span class="ml-track"><i class="${type === 'sentiment' ? key : ''}" style="width:${width}%"></i></span>
  </button>`;
}

function dashboard(s: AnalysisSummary) {
  if (!s.total) return `<section class="panel ml-panel ml-empty">
    <div><h2>Пока нет импортированных отзывов</h2>
      <p>После импорта анализ запустится автоматически. Попробовать модель можно на отдельном тексте.</p></div>
    ${button('К площадкам', 'navigate', 'connections', '', 'data-route="connections"')}
  </section>`;
  const topics = Object.entries(s.topics).filter(([, count]) => count > 0).sort((a, b) => b[1] - a[1]);
  const metrics = [['Всего отзывов', s.total], ['Оценки 1–3', s.low_ratings], ['Текстов обработано', s.analyzed], ['Без текста', s.skipped]] as const;
  return `<div class="panel ml-totals">${metrics.map(([label, value]) => `<div><span>${label}</span><strong>${number(value)}</strong></div>`).join('')}</div>
    ${s.partial ? '<p class="ml-warning">История неполная или последнее обновление не удалось. Показаны сохранённые отзывы.</p>' : ''}
    ${s.pending ? `<p class="subtle">Ожидают анализа · ${number(s.pending)}</p>` : ''}
    <div class="ml-columns">
      <section class="panel ml-panel"><h2>Тональность текста</h2><p>Оценка в звёздах на прогноз не влияет.</p>
        ${(Object.keys(toneNames) as Sentiment[]).map(key => distribution(toneNames[key], s.sentiments[key], s.analyzed, 'sentiment', key)).join('')}
      </section>
      <section class="panel ml-panel"><h2>Возможные темы жалоб</h2><p>У отзыва может быть несколько тем. Нажмите на тему, чтобы увидеть отзывы.</p>
        ${topics.map(([key, count]) => distribution(s.topic_names[key], count, s.analyzed, 'topic', key)).join('') || '<p>Пока нет совпадений по темам.</p>'}
        ${s.issues_with_high_rating ? `<p>Отзывы с темой жалобы и оценкой 4–5 звёзд · ${number(s.issues_with_high_rating)}</p>` : ''}
      </section>
    </div>`;
}

export function analysisPage(loading: boolean, error: string) {
  const s = analysis.summary;
  return `<header class="page-heading"><div><h1>Анализ отзывов</h1><p>Отзывы из кабинетов продавца · Wildberries и Ozon</p></div>
    <div class="heading-actions">${select('mlMarketplace', analysis.marketplace,
      [['', 'Все площадки'], ['wb', 'Wildberries'], ['ozon', 'Ozon']], 'Площадка')}
      ${button('К отзывам', 'ml-reviews', 'reviews')}</div>
    </header>
    <div class="ml-page">
      ${error ? `<div class="panel ml-panel"><p role="alert">${esc(error)}</p>${button('Повторить', 'live-reload', 'refresh')}</div>` :
        loading || !s ? '<p role="status">Загрузка…</p>' : `
        <div class="ml-status"><span>${icon('shield', 17)} RuBERT · обработка на этом компьютере</span>${modelStatus(s)}</div>
        ${s.total ? dashboard(s) + testPanel(s) : testPanel(s) + dashboard(s)}
        <p class="subtle">Модель может ошибаться. Уверенность относится только к тональности текста. Жалоба может быть написана нейтральным тоном.</p>`}
    </div>`;
}
