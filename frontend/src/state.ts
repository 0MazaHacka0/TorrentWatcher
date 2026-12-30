import { computed, ref, watch } from 'vue';
import { defineStore } from 'pinia';
import { createI18n } from 'vue-i18n';
import { api } from './api';
import type { Binding, Session, Topic } from './api';

export const preferences = {
  locale: ref<'en' | 'ru'>(localStorage.getItem('tw-language') === 'en' ? 'en' : 'ru'),
  theme: ref(localStorage.getItem('tw-theme') || 'dark'),
};

export const i18n = createI18n({
  legacy: false, locale: preferences.locale.value, fallbackLocale: 'en', messages: {
    en: { overview: 'Overview', torrents: 'Torrents', clients: 'Download clients', indexers: 'Indexers', trackers: 'Trackers',
      updates: 'Updates', activity: 'Activity logs', settings: 'Settings', notifications: 'Notifications' },
    ru: { overview: 'Обзор', torrents: 'Торренты', clients: 'Клиенты загрузки', indexers: 'Индексаторы', trackers: 'Трекеры',
      updates: 'Обновления', activity: 'Журнал', settings: 'Настройки', notifications: 'Уведомления' },
  },
});
watch(preferences.locale, value => {
  i18n.global.locale.value = value;
  document.documentElement.lang = value;
  localStorage.setItem('tw-language', value);
}, {immediate: true});
watch(preferences.theme, value => {
  document.documentElement.dataset.theme = value;
  localStorage.setItem('tw-theme', value);
}, {immediate: true});

export function tx(en: string, ru: string) {
  return preferences.locale.value === 'ru' ? ru : en;
}

const labels: Record<string, [string, string]> = {
  unknown: ['Unknown', 'Нет данных'], online: ['Online', 'Доступен'], offline: ['Offline', 'Недоступен'],
  auth_error: ['Authentication failed', 'Ошибка авторизации'], enabled: ['Enabled', 'Включено'], disabled: ['Disabled', 'Отключено'],
  missing: ['Not in client', 'Нет в клиенте'], working: ['Working', 'Работает'], not_registered: ['Not Registered', 'Not Registered'],
  unreachable: ['Tracker unreachable', 'Трекер недоступен'], mixed: ['Mixed tracker status', 'Разные ответы трекеров'],
  queued: ['Queued', 'В очереди'], running: ['Running', 'В процессе'],
  awaiting_approval: ['Awaiting approval', 'На подтверждении'], succeeded: ['Completed', 'Выполнено'],
  failed: ['Failed', 'Ошибка'], no_change: ['No change', 'Без изменений'], uncertain: ['Needs reconciliation', 'Нужна сверка'],
  cleanup_pending: ['Removal pending', 'Ожидает удаления'], rejected: ['Rejected', 'Отклонено'],
  cancelled: ['Cancelled', 'Отменено'], pausedUP: ['Paused', 'На паузе'], pausedDL: ['Paused', 'На паузе'],
  stoppedUP: ['Stopped', 'Остановлен'], stoppedDL: ['Stopped', 'Остановлен'],
  uploading: ['Seeding', 'Раздаётся'], stalledUP: ['Seeding', 'Раздаётся'],
  downloading: ['Downloading', 'Загружается'], stalledDL: ['Stalled download', 'Ожидает пиров'],
  seeding: ['Seeding', 'Раздаётся'], stopped: ['Stopped', 'Остановлен'], stalled: ['Waiting for peers', 'Ждёт пиров'],
  queued_torrent: ['Queued', 'В очереди'], checking: ['Checking', 'Проверка'], moving: ['Moving', 'Перемещается'],
  torrent_error: ['Client error', 'Ошибка клиента'], missing_files: ['Files missing', 'Нет файлов'],
  unassigned: ['No clients', 'Нет клиентов'],
  tracker_registered: ['On tracker', 'Есть на трекере'], tracker_absent: ['Not found on tracker', 'Не найдена на трекере'],
  tracker_updated: ['Torrent updated', 'Раздача обновлена'],
  manual: ['Require approval', 'После подтверждения'], auto: ['Automatic', 'Автоматически'],
  notify_only: ['Notify only', 'Только уведомления'], warning: ['Warning', 'Предупреждение'],
  error: ['Error', 'Ошибка'], info: ['Info', 'Информация'], success: ['Success', 'Успех'],
  check: ['Tracker check', 'Проверка трекера'], plan: ['Update plan', 'План замены'], install: ['Explicit install', 'Установка'],
  resolving: ['Search source', 'Поиск в источнике'], validating: ['Validate metadata', 'Проверка метаданных'],
  stop_old: ['Stop previous torrent', 'Остановка старого'], add_new: ['Add stopped replacement', 'Добавление замены'],
  recheck: ['Verify data', 'Проверка данных'], start_new: ['Start replacement', 'Запуск замены'],
  retire: ['Remove previous entry', 'Удаление старой записи'], rollback: ['Discard staged entry', 'Отмена добавления'],
};
export function label(value?: string) {
  if (!value) return '—';
  const names = labels[value];
  return names ? tx(...names) : value;
}
export function time(value?: string | null) {
  return value ? new Date(value).toLocaleString(preferences.locale.value === 'ru' ? 'ru-RU' : 'en-GB', {
    month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
  }) : '—';
}
export function date(value?: string | null) {
  return value ? new Date(value).toLocaleString(preferences.locale.value === 'ru' ? 'ru-RU' : 'en-GB', {
    year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
  }) : '—';
}
export function size(value?: number) {
  if (value === undefined || value === null) return '—';
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
  const position = value > 0 ? Math.min(Math.floor(Math.log(value) / Math.log(1024)), 4) : 0;
  return (value / 1024 ** Math.max(position, 0)).toLocaleString(undefined, {maximumFractionDigits: 1})
    + ' ' + units[Math.max(position, 0)];
}

export const useSession = defineStore('session', () => {
  const current = ref<Session | null>(null);
  const admin = computed(() => current.value?.role === 'admin');
  const canWrite = computed(() => !!current.value && current.value.role !== 'viewer');
  async function load() { current.value = await api<Session>('auth/me'); }
  async function authenticate(username: string, password: string) {
    current.value = await api<Session>('auth/login', 'POST', {username, password});
  }
  async function logout() { current.value = await api<Session>('auth/logout', 'POST'); }
  return {current, admin, canWrite, load, authenticate, logout};
});

export const toast = ref('');
let toastTimer: ReturnType<typeof setTimeout>;
export function announce(message: string) {
  clearTimeout(toastTimer);
  toast.value = message;
  toastTimer = setTimeout(() => { toast.value = ''; }, 4500);
}

export function problem(error: unknown) {
  return error instanceof Error ? error.message : String(error);
}

/** Status shown for one client assignment: availability first, then the tracker verdict. */
export function bindingStatus(topic: Topic, item: Binding) {
  if (!topic.enabled || !item.enabled) return 'disabled';
  if (['offline', 'auth_error'].includes(item.client_health)) return item.client_health;
  if (item.state === 'missing') return 'missing';
  return item.announce;
}

const severity = ['mixed', 'unreachable', 'auth_error', 'offline', 'missing', 'unknown', 'disabled', 'working'];
/**
 * Worst assignment status for the tracker column, so a partial failure is never shown as healthy.
 * Not Registered belongs to the client torrent (shown next to the client state), so those assignments
 * are left out here; trackerState() then shows the topic as updated on the tracker.
 */
export function topicTrackerStatus(topic: Topic) {
  const states = topic.bindings.map(item => bindingStatus(topic, item)).filter(state => state !== 'not_registered');
  if (!topic.bindings.length) return 'unassigned';
  return severity.find(state => states.includes(state)) ?? 'unknown';
}

/** Public tracker data for a topic; informational, never a replacement trigger. */
export function trackerState(topic: Topic) {
  if (topic.tracker_exists === false) return 'tracker_absent';
  if (!topic.tracker_exists) return '';
  // The topic exists, but a client's torrent is no longer registered: the topic got a new version.
  if (topic.bindings.some(item => bindingStatus(topic, item) === 'not_registered')) return 'tracker_updated';
  const hashes = topic.bindings.map(item => item.active_hash).filter(Boolean);
  if (topic.tracker_hash && hashes.length && !hashes.includes(topic.tracker_hash)) return 'tracker_updated';
  return 'tracker_registered';
}
export const stages = ['resolving', 'validating', 'stop_old', 'add_new', 'recheck', 'start_new', 'retire'] as const;
export const stageDetails: Record<string, [string, string]> = {
  resolving: ['Find the exact topic through Prowlarr', 'Точный поиск темы через Prowlarr'],
  validating: ['Check topic, hash, trackers and file layout', 'Проверка темы, хеша, трекеров и файлов'],
  stop_old: ['Stop the previous torrent without touching files', 'Остановка старой раздачи без изменения файлов'],
  add_new: ['Add stopped with the same path, category and tags', 'Добавление на паузе с тем же путём, категорией и метками'],
  recheck: ['Hash-check existing data before start', 'Хеш-проверка данных перед запуском'],
  start_new: ['Start the verified replacement', 'Запуск проверенной замены'],
  retire: ['Apply the removal policy; files are kept', 'Применение политики удаления, файлы сохраняются'],
};

/* qBittorrent reports many raw states; group them into the normalized torrent states of the spec. */
const clientStates: Record<string, string> = {
  uploading: 'seeding', stalledUP: 'seeding', forcedUP: 'seeding',
  downloading: 'downloading', forcedDL: 'downloading', metaDL: 'downloading', forcedMetaDL: 'downloading', allocating: 'downloading',
  stalledDL: 'stalled', queuedUP: 'queued_torrent', queuedDL: 'queued_torrent',
  pausedUP: 'stopped', pausedDL: 'stopped', stoppedUP: 'stopped', stoppedDL: 'stopped',
  checkingUP: 'checking', checkingDL: 'checking', checkingResumeData: 'checking', moving: 'moving',
  error: 'torrent_error', missingFiles: 'missing_files', missing: 'missing',
};
export function torrentState(raw?: string) { return clientStates[raw ?? ''] ?? 'unknown'; }
export function percent(value?: number | null) {
  return value === undefined || value === null ? '—' : (Math.floor(value * 1000) / 10).toLocaleString() + '%';
}
export function speed(value?: number | null) { return value ? size(value) + '/s' : '0'; }
