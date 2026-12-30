export type Role = 'viewer' | 'operator' | 'admin';
export type Session = { authenticated: boolean; username: string; role: Role };
export type Policy = '' | 'auto' | 'manual' | 'notify_only' | 'disabled';
export type Page<T> = { count: number; next: string | null; previous: string | null; results: T[] };
export type Client = {
  id: string; name: string; base_url: string; username: string; enabled: boolean; tls_verify: boolean;
  timeout: number; storage_group: string; version: string; api_version: string; health: string;
  has_password: boolean; last_seen: string | null;
};
export type Snapshot = {
  name?: string; hash?: string; state?: string; category?: string; tags?: string[];
  save_path?: string; content_path?: string; progress?: number; size?: number; dlspeed?: number; upspeed?: number;
  seeds?: number; peers?: number; ratio?: number;
};
export type Binding = {
  id: string; client: string; client_name: string; client_health: string; active_hash: string;
  enabled: boolean; policy: Policy; interval: number | null; cron: string; state: string; announce: string;
  next_check: string; observed_at: string | null; state_at: string | null; consecutive: number; snapshot: Snapshot;
};
export type Topic = {
  id: string; readonly tracker: string; readonly tracker_name: string; external_id: string; url: string; title: string; enabled: boolean; policy: Policy;
  interval: number | null; cron: string; bindings: Binding[];
  readonly tracker_exists: boolean | null; readonly tracker_hash: string;
  readonly tracker_registered_at: string | null; readonly tracker_checked_at: string | null;
};
export type Event = {
  id: string; created_at: string; level: string; source: string; message: string; code: string;
  topic: string; client: string; actor: string; job: string | null;
};
export type Stats = {
  topics: number; assignments: number; needs_attention: number; updated: number; online: number;
  clients: number; approvals: number; uncertain: number; worker_seen: string | null; recent: Event[];
};
export type Job = {
  id: string; kind: string; state: string; stage: string; error: string; topic_title: string; client_name: string;
  binding: string | null; previous_hash: string; target_hash: string; created_at: string;
  updated_at: string; started_at: string | null; detail: {
    source?: string; remove_old?: boolean; layout_change?: boolean; overwrites?: string[]; overwrite_accepted?: boolean; verified?: boolean; verified_reuse?: number; retired_entry?: string;
    reuse_mismatch?: {name: string; size: number; progress: number}[]; reuse_mismatch_bytes?: number; accepted?: boolean;
    auto_tmm?: boolean; auto_tmm_path?: string; snapshot?: {save_path?: string};
    reconciliation?: {old: string; new: string; at: string}; diff?: {
      added: string[]; removed: string[]; changed: string[]; estimated_reuse: number; total_size: number;
    };
  };
};
export type Indexer = { id: number; name: string; enabled: boolean; protocol: string; redirect: boolean; definition: string };
export type TopicRef = { tracker: string; tracker_name: string; external_id: string };
export type PreviewItem = Snapshot & { hash: string; topics: TopicRef[]; ambiguous: boolean };
export type Preview = { items: PreviewItem[]; total: number; hidden_stopped: number; offset: number; next: number | null };
export type Prowlarr = {
  base_url: string; api_key?: string; has_key: boolean; enabled: boolean;
  tls_verify: boolean; timeout: number;
};
export type Tracker = {
  key: string; readonly name: string; indexer_id: number; fallback_enabled: boolean; fallback_host: string;
  cookie?: string; clear_cookie?: boolean; readonly has_cookie: boolean;
  topic_hosts: string[]; announce_hosts: string[]; auxiliary_hosts: string[];
  readonly builtin_topic_hosts: string[]; readonly builtin_announce_domains: string[]; readonly builtin_auxiliary_domains: string[];
  readonly allowed_topic_hosts: string[]; readonly allowed_announce_domains: string[]; readonly allowed_auxiliary_domains: string[];
  readonly topics: number; readonly url_example: string; readonly prowlarr_definitions: string[];
};
export type TrackerKind = {
  key: string; name: string; canonical_host: string; url_example: string; topic_hosts: string[]; announce_domains: string[];
  auxiliary_domains: string[]; prowlarr_definitions: string[]; configured: boolean;
};
export type Telegram = {
  token?: string; enabled: boolean; chat_id: string; thread_id: number | null; events: string[]; has_token: boolean;
};
export type Settings = {
  policy: Policy; remove_old: boolean; ignore_stopped_topic_overlap: boolean; start_after_verify: boolean; auto_layout_changes: boolean; tracker_info_enabled: boolean; checks_enabled: boolean; check_minutes: number; sync_minutes: number; confirmation_checks: number;
  timezone: string; log_retention_days: number;
};

export class ApiError extends Error {
  constructor(readonly status: number, readonly code: string, message: string) {
    super(message);
  }
}

export async function api<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const token = document.cookie.match(/(?:^|; )csrftoken=([^;]+)/)?.[1] ?? '';
  const response = await fetch('/api/v1/' + path, {
    method, credentials: 'same-origin',
    headers: {
      Accept: 'application/json', ...(body !== undefined ? {'Content-Type': 'application/json'} : {}),
      ...(method !== 'GET' ? {'X-CSRFToken': decodeURIComponent(token)} : {}),
    },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (!response.ok) {
    const data = await response.json().catch(() => null);
    const rawDetails = data?.details;
    const fields = typeof rawDetails === 'object' && rawDetails && !rawDetails.detail
      ? JSON.stringify(rawDetails) : '';
    throw new ApiError(response.status, data?.code ?? '', [data?.message ?? response.statusText, fields].filter(Boolean).join(' '));
  }
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

export function search(values: Record<string, string | number>) {
  return '?' + new URLSearchParams(Object.entries(values).map(([key,value]) => [key, String(value)])).toString();
}
