import { button, esc, icon, number, select } from '../components/ui.ts';
import type { AnalysisSummary, Engine, Prediction, Sentiment } from '../data/marketplaceApi.ts';

type Mode = Engine | 'compare';
export const analysis = {
  marketplace: '',
  engine: 'rubert' as Engine,
  mode: null as Mode | null,
  summary: null as AnalysisSummary | null,
  text: '',
  result: null as Prediction | null,
  qwen: null as Prediction | null,
  failures: {} as Partial<Record<Engine, string>>,
  testing: false,
  error: '',
};

const toneNames = { negative: 'Негативный', mixed: 'Смешанный', neutral: 'Нейтральный', positive: 'Положительный' };
const models = { rubert: 'RuBERT', qwen: 'Qwen3 4B' };

export function clearPreview() {
  analysis.error = '';
  analysis.result = analysis.qwen = null;
  analysis.failures = {};
}

export function previewMode(s: AnalysisSummary): Mode {
  return analysis.mode ?? (s.qwen_installed ? (s.rubert_ready ? 'compare' : 'qwen') : 'rubert');
}

export function previewEngines(mode: Mode): Engine[] {
  return mode === 'compare' ? ['rubert', 'qwen'] : [mode];
}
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

function confidence(score: number | null, engine: Engine) {
  if (score == null) return '';
  const percent = score > .99 ? '&gt;99' : score < .01 ? '&lt;1' : Math.round(score * 100);
  const hint = engine === 'qwen'
    ? 'Вероятность, которую Qwen присвоила выбранной тональности. Высокое значение не гарантирует верный ответ.'
    : 'Оценка выбранной тональности по классификатору RuBERT.';
  return `<span class="subtle" title="${hint}">Уверенность в тоне · ${percent}%</span>`;
}

export function predictionMarkup(result: Prediction, preview = false, text = analysis.text, engine = analysis.engine) {
  const entries = issueEntries(result, text);
  const tag = (key: string) => `<span class="ml-topic">${esc(analysis.summary?.topic_names[key] ?? key)}</span>`;
  return `<div class="ml-result">
    <div class="ml-tags"><span class="ml-tone ${result.sentiment}">${toneNames[result.sentiment]} тон</span>
      ${preview ? '' : entries.map(([key]) => tag(key)).join('')}
      ${confidence(result.score, engine)}
      ${preview && !entries.length ? '<span class="subtle">Явная тема жалобы не найдена</span>' : ''}
    </div>
    ${preview ? entries.map(([key, quote]) =>
      `<blockquote>${tag(key)}<span>${esc(quote)}</span></blockquote>`).join('') : ''}
    ${result.truncated ? '<p class="subtle">Длинный отзыв обработан частично.</p>' : ''}
  </div>`;
}

function modelStatus(s: AnalysisSummary) {
  if (s.engine === 'qwen') {
    if (!s.qwen_installed) return '<span>Для установки выполните <code>npm run setup:llm</code></span>';
    if (s.status === 'running') return `<span role="status">Обработано в выборке · ${number(s.analyzed)} из ${number(s.total - s.skipped)}
      ${button('Приостановить', 'ml-pause')}</span>`;
    return `<span>${s.status === 'error' ? 'Обработка остановлена.' : 'Запуск по запросу'}
      ${s.pending ? button('Обработать все площадки', 'ml-retry', 'sparkles') : ''}</span>`;
  }
  if (s.status === 'ready') return '<span class="ml-ready">RuBERT готов</span>';
  if (s.status === 'running') return `<span role="status">${s.model_loaded
    ? `RuBERT · обработано ${number(s.analyzed)} из ${number(s.total - s.skipped)} текстов в выборке`
    : 'Загружаем модели…'}</span>`;
  return `<div role="alert">${s.status === 'error' ? 'Анализ RuBERT остановлен.' : 'RuBERT не установлен.'}
    ${s.model_loaded ? 'Попробуйте продолжить обработку.' : 'Выполните <code>npm run setup:ml</code> в папке проекта.'}
    ${button('Повторить', 'ml-retry', 'refresh')}</div>`;
}

function previewResults(mode: Mode) {
  if (analysis.error) return `<p class="live-error">${esc(analysis.error)}</p>`;
  if (!analysis.testing && !analysis.result && !analysis.qwen && !Object.keys(analysis.failures).length) return '';
  return `<section class="ml-results" aria-labelledby="ml-results-title">
    <h2 id="ml-results-title">Результаты анализа</h2>
    <div class="ml-comparison ${mode === 'compare' ? 'ml-columns' : ''}">${previewEngines(mode).map(key => {
    const prediction = key === 'rubert' ? analysis.result : analysis.qwen;
    const error = analysis.failures[key];
    return `<article class="ml-model-card"><h3>${models[key]}</h3>${prediction ? predictionMarkup(prediction, true, analysis.text, key) :
      error ? `<p role="alert">${esc(error)}</p>` : '<p role="status">Анализируем отзыв…</p>'}</article>`;
  }).join('')}</div></section>`;
}

function testPanel(s: AnalysisSummary) {
  const mode = previewMode(s);
  const ready = { rubert: s.rubert_ready, qwen: s.qwen_installed, compare: s.rubert_ready && s.qwen_installed };
  const disabled = !ready[mode] || analysis.testing ? 'disabled' : '';
  const options = [['rubert', 'RuBERT'], ['qwen', 'Qwen3 4B'], ['compare', 'Сравнить']] as const;
  return `<section class="panel ml-panel ml-preview">
    <div class="ml-actions ml-preview-heading">
      <div><h2>Проверить отзыв</h2><p>Разовая проверка без сохранения.</p></div>
      <div class="ml-switch" role="group" aria-label="Режим проверки">${options.map(([key, name]) =>
        `<button type="button" data-action="ml-mode" data-value="${key}" aria-pressed="${mode === key}"
          ${!ready[key] || analysis.testing ? 'disabled' : ''}>${name}</button>`).join('')}</div>
    </div>
    ${!s.qwen_installed ? '<p>Для сравнения установите Qwen командой <code>npm run setup:llm</code>.</p>' : ''}
    <form data-form="ml-preview">
      <label for="ml-text">Текст отзыва</label>
      <textarea id="ml-text" name="mlText" aria-describedby="ml-count" required rows="4"
        placeholder="Что написал покупатель?" ${analysis.testing ? 'readonly' : ''}>${esc(analysis.text)}</textarea>
      <div class="ml-actions ml-preview-actions"><div class="ml-examples"><span class="subtle">Примеры</span>${examples.map(([label, text]) =>
        `<button type="button" class="ml-example" data-action="ml-example" data-value="${esc(text)}" ${disabled}>${label}</button>`).join('')}</div>
        <div class="ml-submit"><span class="subtle" id="ml-count">${previewCount()}</span>
          <button type="submit" class="button primary" ${disabled}>${icon('sparkles', 16)}${analysis.testing ? 'Анализируем…' : 'Проанализировать'}</button></div>
      </div>
    </form>
  </section>`;
}

function workbench(s: AnalysisSummary) {
  return `<div class="ml-workbench">
    ${testPanel(s)}
    <div class="ml-output-panel">
      <div id="ml-output" aria-live="polite">${previewResults(previewMode(s))}</div>
      <div class="ml-results-placeholder">
        <h2>Результаты анализа</h2>
        <div>
          <span class="ml-placeholder-icon">${icon('sparkles', 24)}</span>
          <p>Здесь появятся тональность и темы жалоб с цитатами из отзыва.</p>
        </div>
      </div>
    </div>
  </div>`;
}

function distribution(name: string, count: number, total: number, type: 'sentiment' | 'topic', key: string) {
  const width = total ? count / total * 100 : 0;
  return `<button class="ml-row" data-action="ml-reviews" data-key="${type}" data-value="${esc(key)}" ${count ? '' : 'disabled'}>
    <span>${esc(name)}</span><strong>${number(count)}</strong>${icon('right', 14)}
    <span class="ml-track"><i class="${type === 'sentiment' ? key : ''}" style="width:${width}%"></i></span>
  </button>`;
}

function dashboard(s: AnalysisSummary) {
  const marketplace = select('mlMarketplace', analysis.marketplace,
    [['', 'Все площадки'], ['wb', 'Wildberries'], ['ozon', 'Ozon']], 'Площадка');
  if (!s.total && !analysis.marketplace) return `<section class="panel ml-panel ml-empty">
    <div><h2>Пока нет импортированных отзывов</h2>
      <p>Подключите кабинет Wildberries или Ozon для импорта отзывов.</p></div>
    ${button('К площадкам', 'navigate', 'connections', '', 'data-route="connections"')}
  </section>`;
  const topics = Object.entries(s.topics).filter(([, count]) => count > 0).sort((a, b) => b[1] - a[1]);
  const metrics = [['Всего отзывов', s.total], ['Оценки 1–3', s.low_ratings], ['Текстов обработано', s.analyzed], ['Без текста', s.skipped]] as const;
  return `<section class="ml-dashboard" aria-labelledby="ml-dashboard-title">
    <div class="ml-actions"><h2 id="ml-dashboard-title">Импортированные отзывы</h2>
      ${marketplace}
    </div>
    <div class="ml-status"><span>${select('mlEngine', analysis.engine, [['rubert', 'RuBERT'], ['qwen', 'Qwen3 4B']], 'Модель для импортированных отзывов')}</span>${modelStatus(s)}</div>
    ${!s.total ? '<p class="panel ml-panel">У выбранной площадки пока нет отзывов.</p>' : `
    <div class="panel ml-totals">${metrics.map(([label, value]) => `<div><span>${label}</span><strong>${number(value)}</strong></div>`).join('')}</div>
    ${s.partial ? '<p class="ml-warning">История неполная или последнее обновление не удалось. Показаны сохранённые отзывы.</p>' : ''}
    ${s.pending ? `<p class="subtle">Ожидают анализа · ${number(s.pending)}</p>` : ''}
    <div class="ml-columns">
      <section class="panel ml-panel"><h2>Тональность текста</h2><p>Оценка в звёздах на прогноз не влияет.</p>
        ${(Object.keys(toneNames) as Sentiment[]).filter(key => key in s.sentiments)
          .map(key => distribution(toneNames[key], s.sentiments[key] ?? 0, s.analyzed, 'sentiment', key)).join('')}
      </section>
      <section class="panel ml-panel"><h2>Возможные темы жалоб</h2><p>У отзыва может быть несколько тем. Нажмите на тему, чтобы увидеть отзывы.</p>
        ${topics.map(([key, count]) => distribution(s.topic_names[key], count, s.analyzed, 'topic', key)).join('') || '<p>Пока нет совпадений по темам.</p>'}
        ${s.issues_with_high_rating ? `<p>Отзывы с темой жалобы и оценкой 4–5 звёзд · ${number(s.issues_with_high_rating)}</p>` : ''}
      </section>
    </div>`}</section>`;
}

export function analysisPage(loading: boolean, error: string) {
  const s = analysis.summary;
  return `<header class="page-heading"><div><h1>Анализ отзывов</h1><p>Отзывы из кабинетов продавца · Wildberries и Ozon</p></div>
    <div class="heading-actions">${button('К отзывам', 'ml-reviews', 'reviews')}</div>
    </header>
    <div class="ml-page">
      ${error ? `<div class="panel ml-panel"><p role="alert">${esc(error)}</p>${button('Повторить', 'live-reload', 'refresh')}</div>` :
        loading || !s ? '<p role="status">Загрузка…</p>' : `
        <div class="ml-status"><span>${icon('shield', 17)} Обработка на этом компьютере</span>
          ${!s.total ? (s.qwen_installed && s.rubert_ready ? '<span class="ml-ready">RuBERT и Qwen3 4B установлены</span>' : modelStatus(s)) : ''}</div>
        ${workbench(s)}${dashboard(s)}`}
    </div>`;
}
