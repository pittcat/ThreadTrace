const BASE = '/api'

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(`${BASE}${path}`, {
    headers: { 'Content-Type': 'application/json' },
    ...init,
  })
  if (!resp.ok) {
    const text = await resp.text()
    throw new Error(`${resp.status}: ${text.slice(0, 200)}`)
  }
  return resp.json()
}

export interface SourceInfo { subsource_key: string; display_name: string; community: string; enabled: boolean; phase2: boolean }
export interface KeyStatus { configured: boolean; source: 'ui' | 'env' | 'none'; base_url: string; model: string; key_hint: string }
export interface StoryCard { story_id: number; thread_id: number; title: string; status: string; fail_reason: string; trend_class: string; lifecycle_stage: string; embedded_significance: string; community: string; message_count: number; relevance_score: number; base_score: number; noise_score: number; pinned: boolean; analysis_source?: string; mock_derived?: boolean; needs_real_reanalysis?: boolean }
export interface Term { id: number; term: string; difficulty: string; brief: string; linux_view: string; llvm_view: string; embedded_view: string; occurrence_count: number; status: string }
export interface Pin { pin_id: number; thread_id: number; note: string; subject: string; title: string; story_id: number | null; lifecycle_stage: string; trend_class: string; message_count: number; last_activity_at: string }

const post = (path: string, body?: any) => req(path, { method: 'POST', body: body ? JSON.stringify(body) : undefined })

export const api = {
  sources: () => req<{ sources: SourceInfo[] }>('/settings/sources'),
  toggleSource: (key: string, enabled: boolean) => req('/settings/sources', { method: 'PUT', body: JSON.stringify({ subsource_key: key, enabled }) }),
  keyStatus: () => req<KeyStatus>('/settings/model-key'),
  saveKey: (api_key: string, base_url: string, model: string) => req<{ verification: any }>('/settings/model-key', { method: 'POST', body: JSON.stringify({ api_key, base_url, model }) }),
  deleteKey: () => req('/settings/model-key', { method: 'DELETE' }),
  weights: () => req<Record<string, any>>('/settings/weights'),
  saveWeights: (w: Record<string, any>) => req('/settings/weights', { method: 'PUT', body: JSON.stringify(w) }),
  daily: (date: string) => req<any>(`/reports/daily/${date}`),
  generateDaily: (date: string) => post(`/reports/daily/${date}/generate`),
  weekly: (week: string) => req<any>(`/reports/weekly/${week}`),
  generateWeekly: (week: string) => post(`/reports/weekly/${week}/generate`),
  monthly: (month: string) => req<any>(`/reports/monthly/${month}`),
  generateMonthly: (month: string) => post(`/reports/monthly/${month}/generate`),
  reports: () => req<{ reports: any[] }>('/reports'),
  story: (id: number) => req<any>(`/stories/${id}`),
  retryStory: (id: number) => req<{ status: string; fail_reason: string }>(`/stories/${id}/retry`, { method: 'POST' }),
  collect: (key: string) => req<Record<string, any>>(`/collect/${key}`, { method: 'POST' }),
  collectSchedule: () => req<{ interval_minutes: number; interval_hours: number; sources: { subsource_key: string; display_name: string; last_started_at: string | null; last_status: string | null; last_created: number | null; last_error: string | null }[] }>('/collect/schedule'),
  collectAll: () => post('/collect'),
  analyzeThread: (id: number) => req<{ status: string; fail_reason: string }>(`/threads/${id}/analyze`, { method: 'POST' }),
  mockContamination: () => req<any>('/analysis/mock-contamination'),
  reanalyzeMock: (limit: number) => post('/analysis/reanalyze-mock', { limit, confirm: true }),
  reanalyzeJob: (jobId: string) => req<any>(`/analysis/reanalyze-mock/${jobId}`),
  terms: () => req<{ terms: Term[] }>('/terms'),
  reviewTerm: (id: number, patch: Record<string, string>) => post(`/terms/${id}/review`, patch),
  expandTerm: (id: number) => post(`/terms/${id}/expand`),
  pins: () => req<{ pins: Pin[] }>('/pins'),
  addPin: (thread_id: number, note = '') => post('/pins', { thread_id, note }),
  removePin: (thread_id: number) => req(`/pins/${thread_id}`, { method: 'DELETE' }),
  whitelist: () => req<{ entries: string[] }>('/settings/whitelist'),
  addWhitelist: (entry: string) => req('/settings/whitelist', { method: 'POST', body: JSON.stringify({ entry }) }),
  delWhitelist: (entry: string) => req(`/settings/whitelist/${encodeURIComponent(entry)}`, { method: 'DELETE' }),
}
