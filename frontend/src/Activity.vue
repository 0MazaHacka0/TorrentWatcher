<script setup lang="ts">
import {onMounted, onUnmounted, ref, watch} from 'vue';
import {useRoute} from 'vue-router';
import {api, search} from './api';
import type {Event, Page} from './api';
import Badge from './Badge.vue';
import Icon from './Icon.vue';
import Pagination from './Pagination.vue';
import {label, problem, time, tx} from './state';

const route = useRoute();
const entries = ref<Page<Event>>();
const query = ref(String(route.query.q || ''));
const level = ref('');
const audit = ref('');
const page = ref(1);
const error = ref('');
let interval: ReturnType<typeof setInterval>;
let debounce: ReturnType<typeof setTimeout>;
let sequence = 0;
function params() { return search({q:query.value, level:level.value, audit: audit.value, page:page.value}); }
async function load() {
  const token = ++sequence;
  try {
    const recorded = await api<Page<Event>>('logs' + params());
    if (token === sequence) { entries.value = recorded; error.value = ''; }
  } catch (e) { if (token === sequence) error.value = problem(e); }
}
function pager(next: number) { page.value = next; void load(); }
watch([query,level,audit], () => { page.value = 1; clearTimeout(debounce); debounce = setTimeout(load,230); });
onMounted(() => { void load(); interval = setInterval(() => { if (!document.hidden) void load(); },12000); });
onUnmounted(() => { clearTimeout(debounce); clearInterval(interval); });
</script>
<template>
  <div class="page-heading"><div><h1>{{ tx('Activity logs','Журнал событий') }}</h1><p>{{ tx('Search tracker, client and update events.', 'Поиск по событиям трекеров, клиентов и задач обновления.') }}</p></div>
    <div class="heading-actions"><a class="button" :href="'/api/v1/logs/export' + params()"><Icon name="download"/>{{ tx('Export CSV','Скачать CSV') }}</a></div>
  </div>
  <p v-if="error" class="problem" role="alert">{{ error }}</p>
  <section class="panel log-panel">
    <div class="panel-heading"><div><h2>{{ tx('Event history','История событий') }}</h2><p>{{ tx('Search update stages, tracker responses and audit records.', 'Поиск по этапам замен, ответам трекеров и записям аудита.') }}</p></div></div>
    <div class="table-tools">
      <label class="search-box"><Icon name="search"/><input v-model="query" type="search" :aria-label="tx('Search activity logs','Поиск по журналу')" :placeholder="tx('Message, source or job ID…','Сообщение, источник или ID задачи…')"></label>
      <label class="filter-select"><select v-model="level" :aria-label="tx('Level','Уровень')">
        <option value="">{{ tx('All levels','Все уровни') }}</option>
        <option v-for="item in ['info','warning','error','success']" :key="item" :value="item">{{ label(item) }}</option>
      </select></label>
      <label class="filter-select"><select v-model="audit" :aria-label="tx('Event type','Тип событий')">
        <option value="">{{ tx('All events','Все события') }}</option><option value="1">{{ tx('Audit only','Только аудит') }}</option>
      </select></label>
    </div>
    <div class="table-scroll"><table><thead><tr><th>{{ tx('Time','Время') }}</th><th>{{ tx('Level','Уровень') }}</th><th>{{ tx('Source','Источник') }}</th><th>{{ tx('Event','Событие') }}</th></tr></thead>
      <tbody>
        <tr v-for="item in entries?.results" :key="item.id">
          <td class="log-time"><time :datetime="item.created_at">{{ time(item.created_at) }}</time></td><td><Badge :state="item.level"/></td><td class="log-source">{{ item.source }}</td>
          <td class="log-message">{{ item.message }}<small>{{ [item.code,item.topic,item.client,item.actor].filter(Boolean).join(' · ') }}</small></td>
        </tr>
        <tr v-if="!entries?.results.length"><td class="empty" colspan="4">{{ entries ? tx('No events match your filters.','Нет событий, подходящих под фильтр.') : tx('Loading…','Загрузка…') }}</td></tr>
      </tbody>
    </table></div>
    <Pagination v-if="entries" :page="page" :shown="entries.results.length" v-bind="entries" @change="pager"/>
  </section>
</template>
