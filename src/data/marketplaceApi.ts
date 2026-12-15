export type SellerMarketplace = 'wb' | 'ozon';
export type Sentiment = 'negative' | 'neutral' | 'positive';

export interface Prediction {
  sentiment: Sentiment;
  score: number;
  topic: string | null;
  evidence: string | null;
  issues: Record<string, string>;
  truncated: boolean;
}

export interface AnalysisSummary {
  status: 'unavailable' | 'running' | 'ready' | 'error';
  version: string;
  model_loaded: boolean;
  preview_limit: number;
  total: number;
  analyzed: number;
  skipped: number;
  pending: number;
  low_ratings: number;
  issues_with_high_rating: number;
  partial: boolean;
  sentiments: Record<Sentiment, number>;
  topics: Record<string, number>;
  topic_names: Record<string, string>;
}

export interface SellerConnection {
  marketplace: SellerMarketplace;
  connected: boolean;
  busy: boolean;
  review_count: number;
  last_synced_at: string | null;
  partial: boolean;
  sync_error: string | null;
}

export interface ImportedReview {
  marketplace: SellerMarketplace;
  external_id: string;
  sku: string;
  product_name: string;
  rating: number;
  text: string;
  published_at: string;
  analysis: Prediction | null;
}

export interface ImportedPage {
  items: ImportedReview[];
  total: number;
}

async function request<T>(path: string, method = 'GET', payload?: object, signal?: AbortSignal): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  if (method !== 'GET') headers['X-Signal-Request'] = '1';
  if (payload) headers['Content-Type'] = 'application/json';
  const response = await fetch(`/api/v1/${path}`, {
    method, headers, signal, cache: 'no-store', body: payload ? JSON.stringify(payload) : undefined,
  });
  if (response.status === 204) return undefined as T;
  if (!response.headers.get('content-type')?.includes('application/json')) {
    throw new Error('Запустите Python-сервер и откройте Сигнал на его порту.');
  }
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Не удалось выполнить запрос.');
  return data;
}

export const marketplaceApi = {
  summary: (marketplace: string, signal?: AbortSignal) =>
    request<AnalysisSummary>(marketplace ? `analysis?marketplace=${encodeURIComponent(marketplace)}` : 'analysis', 'GET', undefined, signal),
  runAnalysis: () => request<{ status: string }>('analysis/run', 'POST'),
  preview: (text: string) => request<Prediction>('analysis/preview', 'POST', { text }),
  connections: (signal?: AbortSignal) => request<{ items: SellerConnection[] }>('connections', 'GET', undefined, signal),
  connect: (marketplace: SellerMarketplace, apiKey: string, clientId?: string) => request<{ items: SellerConnection[] }>(
    `connections/${marketplace}`, 'PUT', { api_key: apiKey, client_id: clientId },
  ),
  sync: (marketplace: SellerMarketplace) => request<{ items: SellerConnection[] }>(`connections/${marketplace}/sync`, 'POST'),
  disconnect: (marketplace: SellerMarketplace) => request<void>(`connections/${marketplace}`, 'DELETE'),
  reviews: (filters: URLSearchParams, signal?: AbortSignal) => request<ImportedPage>(`reviews?${filters}`, 'GET', undefined, signal),
};
