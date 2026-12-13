<script setup lang="ts">
import {computed, onMounted, onUnmounted, ref, watch} from 'vue';
import {useRoute} from 'vue-router';
import {api, search} from './api';
import type {Event, Job, Page} from './api';
import Badge from './Badge.vue';
import Icon from './Icon.vue';
import Pipeline from './Pipeline.vue';
import Modal from './Modal.vue';
import Pagination from './Pagination.vue';
import {announce, label, problem, size, time, tx, useSession} from './state';

const route = useRoute();
const session = useSession();
const jobs = ref<Page<Job>>();
const selected = ref<Job>();
const history = ref<Event[]>([]);
const filter = ref('');
const page = ref(1);
const error = ref('');
const jobError = ref('');
const busy = ref(false);
const acceptOverwrite = ref(false);
const overwrites = computed(() => selected.value?.detail.overwrites ?? []);
const options = ['queued','running','awaiting_approval','succeeded','no_change','failed','uncertain','cleanup_pending','rejected','cancelled'];
const actions: Record<string, [string,string]> = {
  approve:['Approve replacement','Подтвердить замену'], reject:['Reject','Отклонить'],
  cancel:['Cancel','Отменить'], reconcile:['Inspect both hashes','Сверить оба хеша'],
  rollback:['Discard staged entry','Убрать добавленную запись'], cleanup:['Retry old entry removal','Повторить удаление старой записи'],
  retry:['Retry from preflight','Повторить с проверки'], 'keep-old':['Keep previous entry','Оставить старую запись'],
};
const allowed = computed(() => {
  if (!session.canWrite || !selected.value?.binding) return [];
  const job = selected.value;
  if (job.state === 'awaiting_approval') return ['approve','reject'];
  if (job.state === 'uncertain') return ['reconcile', ...(!['start_new','retire'].includes(job.stage) ? ['rollback'] : [])];
  if (job.state === 'cleanup_pending') return ['cleanup','keep-old'];
  if (job.state === 'queued' && !job.stage) return ['cancel'];
  if (['failed','cancelled'].includes(job.state) && job.kind !== 'install') return ['retry'];
  return [];
});
let timer: ReturnType<typeof setInterval>;
async function load() {
  try {
    jobs.value = await api<Page<Job>>('jobs' + search({page:page.value,state:filter.value,binding:String(route.query.binding||'')}));
    error.value = '';
    if (selected.value && !busy.value) await show(selected.value);
  } catch (e) { error.value = problem(e); }
}
async function show(job: Job) {
  if (selected.value?.id !== job.id) acceptOverwrite.value = false;
  selected.value = job;
  jobError.value = '';
  const id = job.id;
  try {
    const [latest, events] = await Promise.all([api<Job>('jobs/' + id),api<Page<Event>>('logs' + search({q:id,page_size:100}))]);
    if (selected.value?.id === id) { selected.value = latest; history.value = events.results; }
  } catch (e) { if (selected.value?.id === id) jobError.value = problem(e); }
}
async function act(name: string) {
  if (!selected.value || busy.value) return;
  busy.value = true;
  jobError.value = '';
  try {
    const body = name === 'approve' && overwrites.value.length ? {accept_overwrite: acceptOverwrite.value} : undefined;
    const latest = await api<Job>('jobs/' + selected.value.id + '/' + name,'POST',body);
    announce(tx('Action recorded.', 'Действие принято.'));
    await show(latest);
    await load();
  } catch (e) { jobError.value = problem(e); }
  finally { busy.value = false; }
}
watch([filter,() => route.query.binding], () => { page.value = 1; void load(); });
onMounted(() => {
  if (typeof route.query.job === 'string') {
    api<Job>('jobs/' + route.query.job).then(show).catch(e => { error.value = problem(e); });
  }
  void load(); timer = setInterval(() => { if (!document.hidden && !busy.value) void load(); },12000); });
onUnmounted(() => clearInterval(timer));
</script>
<template>
  <div class="page-heading"><div><h1>{{ tx('Updates','Обновления') }}</h1><p>{{ tx('Review tracker checks, replacement plans and verified version history.', 'Проверки трекеров, планы замены и история версий.') }}</p></div>
    <RouterLink v-if="route.query.binding" to="/updates" class="button">{{ tx('All assignments','Все назначения') }}</RouterLink>
  </div>
  <p v-if="error" class="problem" role="alert">{{ error }}</p>
  <section class="panel torrent-panel">
    <div class="panel-heading"><div><h2>{{ tx('Job history','История задач') }}</h2><p>{{ tx('Open a job to see its stages, file diff and events.', 'Откройте задачу, чтобы увидеть этапы, изменения файлов и события.') }}</p></div></div>
    <div class="table-tools"><span class="tools-spacer"></span><label class="filter-select"><span class="sr-only">{{ tx('Job state','Состояние задачи') }}</span><select v-model="filter"><option value="">{{ tx('All states','Все состояния') }}</option><option v-for="item in options" :key="item" :value="item">{{ label(item) }}</option></select></label></div>
    <div class="table-scroll"><table><thead><tr><th>{{ tx('Topic and client','Тема и клиент') }}</th><th>{{ tx('State','Состояние') }}</th><th>{{ tx('Stage','Этап') }}</th><th>{{ tx('Last change','Изменено') }}</th></tr></thead>
      <tbody><tr v-for="job in jobs?.results" :key="job.id">
        <td><button class="torrent-name" @click="history = []; show(job)"><span class="glyph torrent-icon box"><Icon name="updates"/></span><span><strong>{{ job.topic_title || label(job.kind) }}</strong><small>{{ job.client_name }} · {{ label(job.kind) }}</small></span></button></td>
        <td><Badge :state="job.state"/></td><td>{{ label(job.stage) }}</td><td>{{ time(job.updated_at) }}</td>
      </tr><tr v-if="!jobs?.results.length"><td class="empty" colspan="4">{{ jobs ? tx('No matching jobs.','Задачи не найдены.') : tx('Loading…','Загрузка…') }}</td></tr></tbody>
    </table></div>
    <Pagination v-if="jobs" :page="page" :shown="jobs.results.length" v-bind="jobs" @change="page = $event; load()"/>
  </section>
  <Modal v-if="selected" wide :title="selected.topic_title || label(selected.kind)" @close="selected = undefined">
    <div class="dialog-body">
      <div class="inline"><Badge :state="selected.state"/><span>{{ selected.client_name }} · {{ label(selected.kind) }}</span></div>
      <Pipeline v-if="selected.stage" :job="selected"/>
      <dl class="binding-meta">
        <dt>{{ tx('Previous hash','Старый хеш') }}</dt><dd class="mono">{{ selected.previous_hash || '—' }}</dd>
        <dt>{{ tx('New hash','Новый хеш') }}</dt><dd class="mono">{{ selected.target_hash || '—' }}</dd>
        <dt>{{ tx('Source','Источник') }}</dt><dd>{{ selected.detail.source || '—' }}</dd>
        <dt>{{ tx('Stage','Этап') }}</dt><dd>{{ label(selected.stage) }} {{ selected.error }}</dd>
        <dt v-if="selected.detail.verified">{{ tx('Verified data','Проверенные данные') }}</dt><dd v-if="selected.detail.verified">{{ size(selected.detail.verified_reuse) }}</dd>
        <dt v-if="selected.detail.reconciliation">{{ tx('Observed state','Состояние при сверке') }}</dt><dd v-if="selected.detail.reconciliation">{{ label(selected.detail.reconciliation.old) }} / {{ label(selected.detail.reconciliation.new) }}</dd>
      </dl>
      <div v-if="selected.detail.diff" class="binding-card">
        <p>{{ tx('Estimated data reuse','Оценка повторного использования') }} {{ size(selected.detail.diff.estimated_reuse) }} / {{ size(selected.detail.diff.total_size) }}</p>
        <details v-for="key in ['added','removed','changed'] as const" :key="key">
          <summary>{{ key === 'added' ? tx('Added','Добавлено') : key === 'removed' ? tx('Removed','Удалено') : tx('Changed','Изменено') }} ({{ selected.detail.diff[key].length }})</summary>
          <ul><li v-for="file in selected.detail.diff[key]" :key="file">{{ file }}</li></ul>
        </details>
      </div>
      <div v-if="selected.state === 'awaiting_approval' && selected.detail.layout_change" class="binding-card" role="note">
        <p><strong>{{ tx('The new version changes the file layout.','Новая версия меняет состав файлов.') }}</strong>
          {{ tx('Removed or renamed files stay on disk untouched; new files are downloaded next to them.','Удалённые и переименованные файлы остаются на диске без изменений, новые скачиваются рядом.') }}</p>
        <template v-if="overwrites.length">
          <p class="problem">{{ tx('qBittorrent will rewrite the resized files listed under “Changed”. The previous torrent will no longer verify these files and is kept stopped; its entry is not removed.','qBittorrent перезапишет файлы с изменённым размером (список «Изменено»). Старая раздача больше не пройдёт проверку этих файлов и останется остановленной, её запись не удаляется.') }}</p>
          <div class="check-list"><label><input v-model="acceptOverwrite" type="checkbox">
            {{ tx('I accept that these files will be overwritten or I have a backup.','Я согласен на перезапись этих файлов или у меня есть резервная копия.') }}</label></div>
        </template>
      </div>
      <p v-if="jobError" class="problem" role="alert">{{ jobError }}</p>
      <div class="form-actions">
        <button v-for="name in allowed" :key="name" :class="['button',name === 'approve' ? 'primary' : 'secondary']" :disabled="busy || (name === 'approve' && overwrites.length > 0 && !acceptOverwrite)" @click="act(name)">{{ tx(...actions[name]) }}</button>
      </div>
      <section v-if="history.length" class="binding-card">
        <h3>{{ tx('Job events','События задачи') }}</h3>
        <ul class="job-events"><li v-for="item in history" :key="item.id"><time>{{ time(item.created_at) }}</time><Badge :state="item.level"/><span>{{ item.message }}</span></li></ul>
        <RouterLink class="quiet-link" :to="{path:'/activity',query:{q:selected.id}}">{{ tx('Open in activity log','Открыть в журнале') }}</RouterLink>
      </section>
    </div>
  </Modal>
</template>
