<script setup lang="ts">
import {computed, onMounted, ref} from 'vue';
import {api} from './api';
import type {Indexer, Page, Prowlarr, Tracker, TrackerKind} from './api';
import {announce, problem, tx} from './state';
import Icon from './Icon.vue';
import Modal from './Modal.vue';
import TrackerIcon from './TrackerIcon.vue';

type Draft = {
  key: string; indexer_id: number; fallback_enabled: boolean; fallback_host: string; cookie: string;
  clear_cookie: boolean; has_cookie: boolean;
};

const records = ref<Tracker[]>([]);
const kinds = ref<TrackerKind[]>([]);
const indexers = ref<Indexer[]>([]);
const prowlarrReady = ref(false);
const indexerError = ref('');
const error = ref('');
const editor = ref(false);
const editing = ref<Tracker>();
const busy = ref(false);
const draft = ref<Draft>(empty());
const unconfigured = computed(() => kinds.value.filter(kind => !kind.configured));
const kind = computed(() => kinds.value.find(item => item.key === draft.value.key));
const name = computed(() => editing.value?.name ?? kind.value?.name ?? '');
const hosts = computed(() => editing.value?.allowed_topic_hosts ?? kind.value?.topic_hosts ?? []);
const canonical = computed(() => kind.value?.canonical_host ?? '');
/* Indexers whose Prowlarr definition matches the tracker come first and are marked as suggested. */
const options = computed(() => {
  const hints = (editing.value?.prowlarr_definitions ?? kind.value?.prowlarr_definitions ?? []).map(item => item.toLowerCase());
  const suggested = (item: Indexer) => hints.includes(item.definition.toLowerCase());
  return [...indexers.value]
    .sort((a, b) => Number(suggested(b)) - Number(suggested(a)))
    .map(item => ({...item, suggested: suggested(item)}));
});

function empty(): Draft {
  return {key: '', indexer_id: 0, fallback_enabled: false, fallback_host: '', cookie: '', clear_cookie: false, has_cookie: false};
}
function canonicalHost(row: Tracker) {
  return kinds.value.find(item => item.key === row.key)?.canonical_host ?? '';
}
function indexerName(row: Tracker) {
  return indexers.value.find(item => item.id === row.indexer_id)?.name ?? '#' + row.indexer_id;
}
async function load() {
  try {
    const [list, kindList] = await Promise.all([
      api<Page<Tracker>>('trackers?page_size=200'), api<{items: TrackerKind[]}>('tracker-kinds'),
    ]);
    records.value = list.results;
    kinds.value = kindList.items;
  } catch (e) { error.value = problem(e); }
}
async function loadIndexers() {
  indexerError.value = '';
  try {
    const prowlarr = await api<Prowlarr>('sources/prowlarr');
    prowlarrReady.value = Boolean(prowlarr.base_url && prowlarr.has_key);
    if (prowlarrReady.value) indexers.value = (await api<{items: Indexer[]}>('sources/prowlarr/indexers')).items;
  } catch (e) { indexerError.value = problem(e); indexers.value = []; }
}
onMounted(async () => { await load(); await loadIndexers(); });
function edit(row?: Tracker) {
  editing.value = row;
  draft.value = row
    ? {...empty(), key: row.key, indexer_id: row.indexer_id, fallback_enabled: row.fallback_enabled,
      fallback_host: row.fallback_host === canonicalHost(row) ? '' : row.fallback_host, has_cookie: row.has_cookie}
    : {...empty(), key: unconfigured.value[0]?.key ?? ''};
  error.value = '';
  editor.value = true;
  void loadIndexers();
}
async function change(task: () => Promise<void>) {
  if (busy.value) return;
  busy.value = true;
  error.value = '';
  try { await task(); await load(); }
  catch (e) { error.value = problem(e); }
  finally { busy.value = false; }
}
function save() {
  void change(async () => {
    const {key, indexer_id, fallback_enabled, fallback_host, cookie, clear_cookie} = draft.value;
    const body = {indexer_id, fallback_enabled, fallback_host: fallback_host === canonical.value ? '' : fallback_host, cookie, clear_cookie};
    await api(editing.value ? 'trackers/' + key : 'trackers', editing.value ? 'PATCH' : 'POST', editing.value ? body : {key, ...body});
    editor.value = false;
    announce(tx('Tracker saved.', 'Трекер сохранён.'));
  });
}
function remove(row: Tracker) {
  void change(async () => {
    if (!window.confirm(tx('Remove the tracker configuration?', 'Удалить настройки трекера?'))) return;
    await api('trackers/' + row.key, 'DELETE');
    announce(tx('Tracker configuration removed.', 'Настройки трекера удалены.'));
  });
}
</script>
<template>
  <div class="page-heading">
    <div><h1>{{ tx('Trackers','Трекеры') }}</h1><p>{{ tx('Trackers whose topics TorrentWatcher monitors and updates.','Трекеры, темы которых TorrentWatcher отслеживает и обновляет.') }}</p></div>
    <button class="button primary" :disabled="!unconfigured.length" @click="edit()"><Icon name="plus"/>{{ tx('Add tracker','Добавить трекер') }}</button>
  </div>
  <p v-if="error && !editor" class="problem" role="alert">{{ error }}</p>
  <div class="client-grid">
    <section v-for="row in records" :key="row.key" class="panel config-card">
      <div class="config-header"><span class="glyph metric-icon blue"><TrackerIcon :tracker="row.key" fallback="trackers"/></span>
        <span :class="['badge', row.fallback_enabled ? 'teal' : 'muted']"><i></i>{{ tx('Fallback','Резервный запрос') }}: {{ row.fallback_enabled ? tx('enabled','включён') : tx('disabled','выключен') }}</span></div>
      <h2>{{ row.name }}</h2><p class="endpoint">{{ canonicalHost(row) }}</p>
      <div class="config-meta">
        <span v-if="row.indexer_id" class="badge blue"><i></i>Prowlarr: {{ indexerName(row) }}</span>
        <span v-else class="badge amber"><i></i>{{ tx('Indexer not selected','Индексатор не выбран') }}</span>
        <span>{{ tx(`${row.topics} topics`, `тем: ${row.topics}`) }}</span>
      </div>
      <div class="config-actions">
        <button class="button" :disabled="busy" @click="edit(row)"><Icon name="edit"/>{{ tx('Edit','Изменить') }}</button>
        <button class="icon-button danger" :disabled="busy || row.topics > 0"
                :title="row.topics > 0 ? tx('Remove this tracker\'s topics first.','Сначала удалите темы этого трекера.') : tx('Delete','Удалить')"
                :aria-label="tx('Delete','Удалить') + ' ' + row.name" @click="remove(row)"><Icon name="trash"/></button>
      </div>
    </section>
  </div>
  <p v-if="!records.length && !error" class="panel empty-block">{{ tx('Add a tracker to start monitoring its topics.', 'Добавьте трекер, чтобы отслеживать его темы.') }}</p>
  <Modal v-if="editor" :title="editing ? tx(`Edit ${editing.name}`, `Изменить ${editing.name}`) : tx('Add tracker','Добавить трекер')" @close="editor = false">
    <form class="dialog-body" @submit.prevent="save">
      <label v-if="!editing" class="field"><span>{{ tx('Tracker','Трекер') }}</span>
        <select v-model="draft.key" required>
          <option v-for="item in unconfigured" :key="item.key" :value="item.key">{{ item.name }}</option>
        </select></label>
      <fieldset class="form-stack"><legend class="field-legend">Prowlarr</legend>
        <p v-if="!prowlarrReady && !indexerError"><small>{{ tx('Configure Prowlarr in Indexers first.', 'Сначала настройте Prowlarr в разделе «Индексаторы».') }}</small></p>
        <p v-if="indexerError" class="problem" role="alert">{{ indexerError }}</p>
        <label class="field"><span>{{ tx('Indexer','Индексатор') }}</span>
          <select v-if="indexers.length" v-model.number="draft.indexer_id">
            <option :value="0">{{ tx('Select indexer','Выберите индексатор') }}</option>
            <option v-for="item in options" :key="item.id" :value="item.id" :disabled="!item.enabled || item.redirect">{{ item.name }} · {{ item.id }}{{ item.redirect ? ' · redirect' : '' }}{{ item.suggested ? tx(' · suggested',' · рекомендуется') : '' }}</option>
          </select>
          <input v-else v-model.number="draft.indexer_id" type="number" min="0" :placeholder="tx('Indexer ID','ID индексатора')">
        </label>
        <p><small>{{ tx('Select an indexer with proxied downloads enabled.', 'Выберите индексатор с проксированием загрузок.') }}</small></p>
      </fieldset>
      <fieldset class="form-stack"><legend class="field-legend">{{ tx('Direct fallback','Резервный прямой запрос') }}</legend>
        <label class="toggle-row"><span><strong>{{ tx('Enable direct fallback','Включить прямой резервный запрос') }}</strong><small>{{ tx('Used only when Prowlarr cannot establish the topic.', 'Используется, только если Prowlarr не подтвердил тему.') }}</small></span><input v-model="draft.fallback_enabled" class="switch" type="checkbox"></label>
        <label class="field"><span>{{ tx('Approved domain','Разрешённый домен') }}</span>
          <select v-model="draft.fallback_host">
            <option value="">{{ canonical }}</option>
            <option v-for="host in hosts.filter(item => item !== canonical)" :key="host" :value="host">{{ host }}</option>
          </select></label>
        <label class="field"><span>Cookie</span><input v-model="draft.cookie" type="password" autocomplete="new-password" :placeholder="draft.has_cookie ? tx('Already saved','Уже сохранена') : ''"></label>
        <label v-if="draft.has_cookie" class="toggle-row"><span><strong>{{ tx('Clear saved cookie','Сбросить сохранённую cookie') }}</strong></span><input v-model="draft.clear_cookie" class="switch" type="checkbox"></label>
        <p><small>{{ tx(`Use your authorized ${name} session. Never shared or logged.`, `Ваша авторизованная сессия ${name}. Не передаётся и не пишется в журнал.`) }}</small></p>
      </fieldset>
      <p v-if="error" class="problem" role="alert">{{ error }}</p>
      <div class="form-actions"><button class="button secondary" type="button" @click="editor = false">{{ tx('Cancel','Отмена') }}</button><button class="button primary" :disabled="busy || !draft.key">{{ tx('Save tracker','Сохранить трекер') }}</button></div>
    </form>
  </Modal>
</template>
