<script setup lang="ts">
import {computed, onMounted, onUnmounted, ref, watch} from 'vue';
import Badge from './Badge.vue';
import Icon from './Icon.vue';
import Pagination from './Pagination.vue';
import TrackerIcon from './TrackerIcon.vue';
import {api, search} from './api';
import type {Page, Topic} from './api';
import {bindingStatus, date, label, percent, problem, size, time, topicTrackerStatus, torrentState, trackerState, tx} from './state';
import type {Binding} from './api';

const props = defineProps<{compact?: boolean; initialStatus?: string; refreshKey?: number}>();
const emit = defineEmits<{open: [topic: Topic]; loaded: [page: Page<Topic>]}>();

const query = ref('');
const status = ref(props.initialStatus ?? '');
const page = ref(1);
const listing = ref<Page<Topic>>();
const error = ref('');
let ticket = 0;
let timer: ReturnType<typeof setInterval>;
let debounce: ReturnType<typeof setTimeout>;

const lastCheck = computed(() => listing.value?.results
  .flatMap(topic => topic.bindings.map(item => item.observed_at))
  .filter((value): value is string => !!value)
  .sort()
  .at(-1));

async function load() {
  const current = ++ticket;
  try {
    const params = {q: query.value, status: status.value, page: page.value, ...(props.compact ? {page_size: 6} : {})};
    const result = await api<Page<Topic>>('releases' + search(params));
    if (current !== ticket) return;
    listing.value = result;
    error.value = '';
    emit('loaded', result);
  } catch (e) { if (current === ticket) error.value = problem(e); }
}
const VISIBLE_CLIENTS = 2;
/* A state read while the client is unreachable is the last known one, not the current one. */
function stale(item: Binding) { return ['offline', 'auth_error'].includes(item.client_health); }
function stateTitle(item: Binding) {
  return ['qBittorrent: ' + (item.state || 'unknown'), tx('read','прочитано') + ' ' + time(item.state_at),
    ...(stale(item) ? [tx('client unavailable, last known state','клиент недоступен, последнее известное состояние')] : [])].join(' · ');
}
function inProgress(item: Binding) {
  const value = item.snapshot.progress;
  return typeof value === 'number' && value < 1 && item.state !== 'missing';
}
function others(topic: Topic) {
  return topic.bindings.slice(VISIBLE_CLIENTS).map(item =>
    item.client_name + ': ' + label(torrentState(item.state)) + ', ' + label(bindingStatus(topic, item))).join('; ');
}
function topicSize(topic: Topic) {
  const value = topic.bindings.find(item => item.snapshot.size)?.snapshot.size;
  return value ? size(value) : '';
}
function changePage(next: number) { page.value = next; void load(); }

watch([query, status], () => {
  page.value = 1;
  clearTimeout(debounce);
  debounce = setTimeout(() => { void load(); }, 240);
});
watch(() => props.refreshKey, () => { void load(); });
onMounted(() => { void load(); timer = setInterval(() => { if (!document.hidden) void load(); }, 12000); });
onUnmounted(() => { clearInterval(timer); clearTimeout(debounce); });
defineExpose({load});
</script>

<template>
  <section class="panel torrent-panel" aria-labelledby="torrents-heading">
    <div v-if="compact" class="panel-heading">
      <div><h2 id="torrents-heading">{{ tx('Monitored torrents','Отслеживаемые раздачи') }}</h2><p>{{ tx('Tracker status across your download clients.', 'Статус трекера на всех клиентах загрузки.') }}</p></div>
      <RouterLink class="quiet-link" to="/torrents">{{ tx('View all','Все раздачи') }}</RouterLink>
    </div>
    <div v-else class="panel-heading">
      <div><h2 id="torrents-heading">{{ tx('Topic list','Список тем') }}</h2><p>{{ tx('Open a topic to manage its assigned clients and see version history.', 'Откройте тему, чтобы управлять назначенными клиентами и историей версий.') }}</p></div>
    </div>
    <div class="table-tools">
      <label class="search-box"><Icon name="search"/>
        <input v-model="query" type="search" :aria-label="tx('Search torrents','Поиск раздач')" :placeholder="tx('Search title, topic ID or hash…','Название, ID темы или хеш…')">
      </label>
      <label class="filter-select"><span class="sr-only">{{ tx('Tracker status','Статус трекера') }}</span>
        <select v-model="status">
          <option value="">{{ tx('All statuses','Все статусы') }}</option>
          <option v-for="value in ['not_registered','mixed','unreachable','working','missing']" :key="value" :value="value">{{ label(value) }}</option>
        </select>
      </label>
    </div>
    <p v-if="error" class="problem table-problem" role="alert">{{ error }}</p>
    <div class="table-scroll"><table>
      <thead><tr>
        <th scope="col">{{ tx('Torrent / topic','Раздача / тема') }}</th><th scope="col">{{ tx('Client state','Состояние в клиенте') }}</th>
        <th scope="col">{{ tx('Tracker','Трекер') }}</th><th scope="col"><span class="sr-only">{{ tx('Details','Подробнее') }}</span></th>
      </tr></thead>
      <tbody>
        <tr v-for="topic in listing?.results" :key="topic.id">
          <td><button type="button" class="torrent-name" @click="emit('open', topic)">
            <span class="glyph torrent-icon box"><TrackerIcon :tracker="topic.tracker" fallback="box"/></span>
            <span><strong>{{ topic.title || topic.tracker_name + ' #' + topic.external_id }}</strong>
              <small>{{ topic.tracker_name }} #{{ topic.external_id }}<template v-if="topicSize(topic)"> <span class="middot">·</span> {{ topicSize(topic) }}</template></small></span>
          </button></td>
          <td>
            <ul v-if="topic.bindings.length" class="client-states">
              <li v-for="item in topic.bindings.slice(0, VISIBLE_CLIENTS)" :key="item.id" :class="{stale: stale(item)}">
                <span class="client-label">{{ item.client_name }}</span>
                <Badge :state="torrentState(item.state)" :title="stateTitle(item)"/>
                <Badge v-if="bindingStatus(topic, item) === 'not_registered'" state="not_registered" :title="tx('Tracker reply on this client','Ответ трекера на этом клиенте')"/>
                <small v-if="inProgress(item)" class="progress-text">{{ percent(item.snapshot.progress) }}</small>
              </li>
            </ul>
            <span v-else>—</span>
            <span v-if="topic.bindings.length > VISIBLE_CLIENTS" class="client-overflow" :title="others(topic)">+{{ topic.bindings.length - VISIBLE_CLIENTS }}</span>
          </td>
          <td><div class="tracker-cell">
            <Badge v-if="topicTrackerStatus(topic) !== 'unknown' || !trackerState(topic)" :state="topicTrackerStatus(topic)"/>
            <Badge v-if="trackerState(topic) && (topicTrackerStatus(topic) === 'unknown' || trackerState(topic) !== 'tracker_registered')" :state="trackerState(topic)"
              :title="tx('Prowlarr search, read','Поиск Prowlarr, прочитано') + ' ' + time(topic.tracker_checked_at)"/>
            <small v-if="topic.tracker_registered_at" class="tracker-date">{{ tx('Updated','Обновлена') }} {{ date(topic.tracker_registered_at) }}</small>
          </div></td>
          <td class="row-action"><button class="icon-button" type="button" :aria-label="tx('Manage','Управление') + ' ' + (topic.title || topic.external_id)" @click="emit('open', topic)"><Icon name="dots"/></button></td>
        </tr>
        <tr v-if="!listing?.results.length"><td class="empty" colspan="4">{{ listing ? tx('No torrents match your filters.', 'Нет раздач, подходящих под фильтр.') : tx('Loading topics…','Загрузка тем…') }}</td></tr>
      </tbody>
    </table></div>
    <div v-if="compact && listing" class="table-footer">
      <span>{{ tx('Showing','Показано') }} {{ listing.results.length }} {{ tx('of','из') }} {{ listing.count }}</span>
      <span class="last-check"><Icon name="clock"/>{{ tx('Last check','Последняя проверка') }} {{ time(lastCheck) }}</span>
    </div>
    <Pagination v-else-if="listing" :page="page" :shown="listing.results.length" v-bind="listing" @change="changePage"/>
  </section>
</template>
