import { it } from 'node:test';
import assert from 'node:assert/strict';
import { analysis, analysisPage } from './analysis.ts';
import { importedReviewsPage, live } from './marketplaces.ts';
import type { AnalysisSummary, Prediction } from '../data/marketplaceApi.ts';

const summary: AnalysisSummary = {
  total: 45, analyzed: 42, skipped: 3, pending: 0, low_ratings: 10, issues_with_high_rating: 2,
  status: 'ready', model_loaded: true, partial: true, version: 'test', preview_limit: 20000,
  engine: 'rubert', rubert_ready: true, qwen_installed: false,
  sentiments: { negative: 7, neutral: 5, positive: 30 },
  topics: { leak: 3, delivery: 0 }, topic_names: { leak: 'Протечка', delivery: 'Задержка доставки' },
};
const result: Prediction = {
  topic: 'leak', sentiment: 'positive', score: .88, evidence: 'течёт <b>крышка</b>', truncated: false,
  issues: { leak: 'течёт <b>крышка</b>' },
};

it('provides drill-downs for nonempty topics and sentiments and flags partial history', () => {
  analysis.summary = summary;
  const html = analysisPage(false, '');
  assert.match(html, /data-key="topic" data-value="leak"/);
  assert.doesNotMatch(html, /data-key="topic" data-value="delivery"/);
  assert.match(html, /data-key="sentiment" data-value="negative"/);
  assert.match(html, /История неполная/);
});

it('shows manual setup when weights are missing and disables preview', () => {
  analysis.summary = { ...summary, rubert_ready: false, model_loaded: false, status: 'unavailable' };
  const html = analysisPage(false, '');
  assert.match(html, /npm run setup:ml/);
  assert.match(html, /type="submit" class="button primary" disabled/);
});

it('escapes user text in the preview and highlights a source quote once in the feed', () => {
  analysis.summary = summary;
  analysis.text = '</textarea><script>1</script>';
  analysis.result = result;
  const html = analysisPage(false, '');
  assert.doesNotMatch(html, /<script>|<b>крышка/);
  assert.match(html, /&lt;script&gt;/);
  assert.match(html, /течёт &lt;b&gt;крышка&lt;\/b&gt;/);
  live.loading = false;
  live.reviews = { total: 1, items: [{
    marketplace: 'ozon', external_id: 'a', rating: 5, product_name: '', sku: '1',
    text: 'Удобно, но течёт <b>крышка</b>.', published_at: '2026-10-25T10:00:00Z', analysis: result,
  }] };
  const feed = importedReviewsPage();
  assert.match(feed, /Удобно, но <mark>течёт &lt;b&gt;крышка&lt;\/b&gt;<\/mark>\./);
  assert.equal(feed.match(/течёт/g)?.length, 1);
});

it('shows each issue next to its source and keeps all text in the imported review', () => {
  analysis.summary = summary;
  const text = 'Доставка опоздала. Спасибо, но течёт <b>крышка</b>.';
  analysis.text = text;
  analysis.result = { ...result, issues: { ...result.issues, delivery: 'Доставка опоздала' } };
  const preview = analysisPage(false, '').split('id="ml-output"')[1];
  assert.match(preview, /Задержка доставки[\s\S]*Доставка опоздала[\s\S]*Протечка[\s\S]*течёт &lt;b&gt;/);
  assert.equal(preview.match(/<blockquote>/g)?.length, 2);
  assert.doesNotMatch(preview, /обработан частично/);
  live.loading = false;
  live.reviews = { total: 1, items: [{
    marketplace: 'wb', external_id: 'b', rating: 4, product_name: '', sku: '1',
    text, published_at: '2026-10-25T10:00:00Z', analysis: analysis.result,
  }] };
  const feed = importedReviewsPage();
  assert.match(feed, /<mark>Доставка опоздала<\/mark>\. Спасибо, но <mark>течёт &lt;b&gt;крышка&lt;\/b&gt;<\/mark>\./);
});

it('preserves long pasted reviews and shows the limit before submission', () => {
  analysis.summary = summary;
  analysis.result = null;
  analysis.text = 'я'.repeat(summary.preview_limit) + '😊';
  const html = analysisPage(false, '');
  assert.doesNotMatch(html, /maxlength=/);
  assert.match(html, /😊<\/textarea>/);
  assert.match(html, /Сократите текст на 1 симв/);
});

it('shows Qwen confidence when available and keeps partial results on failure', () => {
  analysis.summary = { ...summary, qwen_installed: true };
  analysis.text = 'Кружка отличная, но течёт <b>крышка</b>.';
  analysis.result = result;
  analysis.qwen = { ...result, sentiment: 'mixed', score: .876 };
  const output = () => analysisPage(false, '').split('id="ml-output"')[1];
  assert.match(output(), /RuBERT[\s\S]*88%[\s\S]*Qwen3 4B[\s\S]*Смешанный тон[\s\S]*присвоила[\s\S]*88%/);
  assert.equal(output().match(/Уверенность в тоне/g)?.length, 2);
  analysis.qwen.score = .9997;
  assert.match(output(), /Уверенность в тоне · &gt;99%/);
  assert.doesNotMatch(output(), /100%/);
  analysis.qwen.score = null;
  assert.equal(output().match(/Уверенность в тоне/g)?.length, 1);
  assert.doesNotMatch(output(), /<b>крышка/);
  analysis.qwen = null;
  analysis.failures = { qwen: 'Ошибка <Qwen>' };
  assert.match(output(), /88%[\s\S]*Ошибка &lt;Qwen&gt;/);
  analysis.failures = {};
  analysis.result = null;
});

it('shows manual Qwen processing and a mixed sentiment drill-down', () => {
  analysis.summary = { ...summary, engine: 'qwen', qwen_installed: true, total: 48, pending: 1, analyzed: 44,
    sentiments: { ...summary.sentiments, mixed: 2 } };
  assert.match(analysisPage(false, ''), /Обработать все площадки/);
  assert.match(analysisPage(false, ''), /data-key="sentiment" data-value="mixed"/);
  analysis.summary.status = 'running';
  assert.match(analysisPage(false, ''), /Приостановить/);
});
