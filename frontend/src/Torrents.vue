<script setup lang="ts">
import {computed, onBeforeUnmount, onMounted, ref} from 'vue';
import {useRoute} from 'vue-router';
import Badge from './Badge.vue';
import Modal from './Modal.vue';
import Icon from './Icon.vue';
import TopicTable from './TopicTable.vue';
import UpdatePanel from './UpdatePanel.vue';
import {api} from './api';
import type {Binding, Client, Job, Page, Policy, Preview, Topic, TrackerKind} from './api';
import {announce, bindingStatus, date, label, percent, problem, size, speed, time, torrentState, trackerState, tx, useSession} from './state';

const session = useSession();
const route = useRoute();
const policies: Policy[] = ['', 'notify_only', 'manual', 'auto', 'disabled'];
const status = String(route.query.status || '');
const refreshKey = ref(0);
const clients = ref<Client[]>([]);
const error = ref('');
const busy = ref(false);
const dialogError = ref('');
const modal = ref<'topic' | 'detail' | 'binding' | 'import' | 'install' | null>(null);
const current = ref<Topic>();
const binding = ref<Binding>();
const topicDraft = ref({url:'', title:'', enabled:true, policy:'' as Policy, interval:null as number | null,
  cron:'', clients: [] as string[]});
const bindingDraft = ref({client:'', active_hash:'', enabled:true, policy:'' as Policy, interval:null as number | null, cron:''});
const installDraft = ref({save_path:'', category:'', tags:''});
const editing = ref(false);
const importClient = ref('');
const preview = ref<Preview>();
const showStopped = ref(false);
const importSearch = ref('');
const loading = ref(false);
const checked = ref<string[]>([]);
const kinds = ref<TrackerKind[]>([]);
const urlExample = computed(() => kinds.value.find(kind => kind.configured)?.url_example ?? '');
const available = computed(() => clients.value.filter(client => !current.value?.bindings.some(item => item.client === client.id)));

function load() { refreshKey.value += 1; }
/* Keep an open topic dialog in step with the periodically refreshed table. */
function synchronize(result: Page<Topic>) {
  if (current.value && modal.value === 'detail') {
    const replacement = result.results.find(item => item.id === current.value?.id);
    if (replacement) current.value = replacement;
  }
}
async function loadClients() {
  let next: string | null = 'clients?page_size=100';
  const items: Client[] = [];
  while (next) {
    const result: Page<Client> = await api<Page<Client>>(next);
    items.push(...result.results);
    next = result.next ? 'clients' + new URL(result.next, window.location.origin).search : null;
  }
  clients.value = items;
}
onMounted(async () => {
  if (session.canWrite) {
    try { [, kinds.value] = await Promise.all([loadClients(), api<{items: TrackerKind[]}>('tracker-kinds').then(result => result.items)]); }
    catch (e) { error.value = problem(e); }
  }
  if (typeof route.query.open === 'string') {
    try { details(await api<Topic>('releases/' + route.query.open)); } catch (e) { error.value = problem(e); }
  } else if (route.query.add && session.canWrite) editTopic();
});

function open(which: typeof modal.value) { dialogError.value = ''; modal.value = which; }
function details(topic: Topic) { current.value = topic; open('detail'); }
function editTopic(topic?: Topic) {
  current.value = topic;
  editing.value = !!topic;
  topicDraft.value = {url: topic?.url ?? '',title: topic?.title ?? '', enabled: topic?.enabled ?? true,
    policy: topic?.policy ?? '', interval: topic?.interval ?? null, cron: topic?.cron ?? '', clients: []};
  open('topic');
}
function editBinding(item?: Binding) {
  binding.value = item;
  bindingDraft.value = {client:item?.client ?? '', active_hash:item?.active_hash ?? '', enabled:item?.enabled ?? true,
    policy: item?.policy ?? '', interval:item?.interval ?? null, cron:item?.cron ?? ''};
  open('binding');
}
function install(item: Binding) {
  binding.value = item;
  installDraft.value = {save_path:'',category:'',tags:''};
  open('install');
}
async function mutate(task: () => Promise<void>) {
  if (busy.value) return;
  busy.value = true;
  dialogError.value = '';
  try { await task(); }
  catch (e) { dialogError.value = problem(e); }
  finally { busy.value = false; }
}
async function refreshTopic() {
  if (current.value) current.value = await api<Topic>('releases/' + current.value.id);
  load();
}
function saveTopic() {
  void mutate(async () => {
    const data = {...topicDraft.value, interval: topicDraft.value.interval || null};
    const {clients: chosen, ...fields} = data;
    const item = current.value?.id
      ? await api<Topic>('releases/' + current.value.id, 'PATCH', fields)
      : await api<Topic>('releases','POST', {...fields, clients:chosen});
    current.value = item;
    open('detail');
    load();
    announce(tx('Topic saved.', 'Тема сохранена.'));
  });
}
function saveBinding() {
  void mutate(async () => {
    if (!current.value) return;
    const url = binding.value ? 'bindings/' + binding.value.id : 'releases/' + current.value.id + '/bindings';
    await api<Binding>(url, binding.value ? 'PATCH' : 'POST', {...bindingDraft.value, interval: bindingDraft.value.interval || null});
    open('detail');
    await refreshTopic();
    announce(tx('Assignment saved.', 'Назначение сохранено.'));
  });
}
function unlink(item?: Binding) {
  void mutate(async () => {
    if (!current.value || !window.confirm(tx('Stop monitoring this entry?', 'Прекратить отслеживание этой записи?'))) return;
    await api(item ? 'bindings/' + item.id : 'releases/' + current.value.id,'DELETE');
    if (item) await refreshTopic();
    else { open(null); current.value = undefined; load(); }
    announce(tx('Monitoring entry removed.', 'Запись мониторинга удалена.'));
  });
}
/* A tracker check finishes in seconds; wait for it so the dialog shows the new observation. */
async function settle(job: Job) {
  for (let attempt = 0; attempt < 30 && (job.state === 'queued' || job.state === 'running'); attempt++) {
    await new Promise(resolve => setTimeout(resolve, 1000));
    job = await api<Job>('jobs/' + job.id);
  }
  await refreshTopic();
}
function queue(item: Binding, action: string, payload?: unknown) {
  void mutate(async () => {
    const job = await api<Job>('bindings/' + item.id + '/' + action, 'POST', payload);
    open('detail');
    announce(tx('Job queued. See Updates for progress.', 'Задача в очереди. Ход выполнения в разделе «Обновления».'));
    await refreshTopic();
    if (action === 'check') settle(job).catch(e => { error.value = problem(e); });
  });
}
function openImport() {
  preview.value = undefined; checked.value = []; importClient.value = ''; showStopped.value = false; importSearch.value = '';
  previewRequest += 1; loading.value = false;
  open('import');
}
/* Previews run outside mutate(): typing must not block on, or be blocked by, an earlier request.
   Only the latest request may update the dialog; slower stale responses are dropped. */
let previewRequest = 0;
let searchTimer: number | undefined;
async function previewImport(offset = 0) {
  window.clearTimeout(searchTimer);
  if (!importClient.value || modal.value !== 'import') return;
  const request = ++previewRequest;
  loading.value = true;
  dialogError.value = '';
  try {
    const result = await api<Preview>('imports/preview','POST',{client:importClient.value,offset,page_size:15,
      include_stopped:showStopped.value,search:importSearch.value.trim()});
    if (request !== previewRequest) return;
    checked.value = [];
    preview.value = result;
  } catch (e) {
    if (request === previewRequest) dialogError.value = problem(e);
  } finally {
    if (request === previewRequest) loading.value = false;
  }
}
function searchImport() {
  window.clearTimeout(searchTimer);
  searchTimer = window.setTimeout(() => { void previewImport(); }, 400);
}
onBeforeUnmount(() => window.clearTimeout(searchTimer));
function commitImport() {
  void mutate(async () => {
    const result = await api<{imported:number}>('imports/commit','POST',{client:importClient.value,hashes:checked.value});
    announce(tx('Assignments imported: ', 'Импортировано назначений: ') + result.imported);
    open(null); load();
  });
}
</script>

<template>
  <div class="page-heading">
    <div><h1>{{ tx('Torrents','Торренты') }}</h1><p>{{ tx('Monitor tracker topics and configure their qBittorrent assignments.', 'Отслеживайте темы трекеров и настраивайте их назначения в qBittorrent.') }}</p></div>
    <div v-if="session.canWrite" class="heading-actions">
      <button class="button" :disabled="!clients.length" @click="openImport"><Icon name="download"/>{{ tx('Import from client','Импорт из клиента') }}</button>
      <button class="button primary" @click="editTopic()"><Icon name="plus"/>{{ tx('Add topic','Добавить тему') }}</button>
    </div>
  </div>
  <p v-if="error" class="problem" role="alert">{{ error }}</p>
  <div class="dashboard-grid">
    <TopicTable :initial-status="status" :refresh-key="refreshKey" @open="details" @loaded="synchronize"/>
    <UpdatePanel/>
  </div>

  <Modal v-if="modal === 'topic'" :title="editing ? tx('Edit topic','Изменить тему') : tx('Add topic','Добавить тему')" @close="open(null)">
    <form class="dialog-body" @submit.prevent="saveTopic">
      <label class="field"><span>{{ tx('Topic URL','URL темы') }}</span><input v-model="topicDraft.url" type="url" required :readonly="editing" :placeholder="urlExample"></label>
      <label class="field"><span>{{ tx('Title for search','Название для поиска') }}</span><input v-model="topicDraft.title" maxlength="300"></label>
      <label class="field"><span>{{ tx('Policy','Политика') }}</span><select v-model="topicDraft.policy"><option v-for="value in policies" :key="value" :value="value">{{ value ? label(value) : tx('Inherit','Наследовать') }}</option></select></label>
      <div class="form-grid">
        <label class="field"><span>{{ tx('Interval, minutes','Интервал, минуты') }}</span><input v-model.number="topicDraft.interval" type="number" min="1" max="10080"></label>
        <label class="field"><span>Cron</span><input v-model="topicDraft.cron" placeholder="*/10 * * * *"></label>
      </div>
      <label class="toggle-row"><span><strong>{{ tx('Monitor this topic','Отслеживать тему') }}</strong><small>{{ tx('Scheduled checks run for every enabled assignment.', 'Проверки по расписанию идут для всех включённых назначений.') }}</small></span><input v-model="topicDraft.enabled" class="switch" type="checkbox"></label>
      <fieldset v-if="!editing && clients.length" class="check-list"><legend>{{ tx('Client assignments','Назначения клиентам') }}</legend>
        <label v-for="client in clients" :key="client.id"><input v-model="topicDraft.clients" :value="client.id" type="checkbox"><span>{{ client.name }}</span><Badge :state="client.enabled ? client.health : 'disabled'"/></label>
      </fieldset>
      <p v-if="dialogError" class="problem" role="alert">{{ dialogError }}</p>
      <div class="form-actions"><button class="button secondary" type="button" @click="editing ? open('detail') : open(null)">{{ tx('Cancel','Отмена') }}</button><button class="button primary" :disabled="busy">{{ tx('Save topic','Сохранить тему') }}</button></div>
    </form>
  </Modal>
  <Modal v-if="modal === 'detail' && current" wide :title="current.title || current.tracker_name + ' #' + current.external_id" @close="open(null)">
    <div class="dialog-body">
      <div class="topic-address"><Icon name="link"/><a :href="current.url" target="_blank" rel="noopener noreferrer"><code>{{ current.url }}</code></a></div>
      <div v-if="session.canWrite" class="heading-actions">
        <button class="button" @click="editTopic(current)"><Icon name="edit"/>{{ tx('Edit topic','Изменить тему') }}</button>
        <button class="button primary" :disabled="!available.length" @click="editBinding()"><Icon name="plus"/>{{ tx('Assign client','Назначить клиента') }}</button>
        <button class="button secondary danger" :disabled="busy" @click="unlink()">{{ tx('Unmonitor','Перестать отслеживать') }}</button>
      </div>
      <dl v-if="current.tracker_checked_at" class="binding-meta">
        <dt>{{ tx('On tracker','На трекере') }}</dt>
        <dd><Badge :state="trackerState(current) || 'unknown'"/> <small>{{ tx('Prowlarr search','поиск Prowlarr') }}</small></dd>
        <dt>{{ tx('Torrent registered','Раздача обновлена') }}</dt><dd>{{ date(current.tracker_registered_at) }}</dd>
        <dt>{{ tx('Tracker hash','Хеш на трекере') }}</dt><dd class="mono">{{ current.tracker_hash || '—' }}</dd>
        <dt>{{ tx('Tracker data read','Данные трекера прочитаны') }}</dt><dd>{{ time(current.tracker_checked_at) }}</dd>
      </dl>
      <p v-if="dialogError" class="problem" role="alert">{{ dialogError }}</p>
      <p v-if="!current.bindings.length">{{ tx('Choose a client to match the existing torrent by its comment.','Назначьте клиента, чтобы найти раздачу по ссылке в комментарии.') }}</p>
      <section v-for="item in current.bindings" :key="item.id" class="binding-card">
        <div class="binding-head"><div class="binding-name"><Icon name="clients"/><h3>{{ item.client_name }}</h3></div>
          <div class="binding-badges"><Badge :state="torrentState(item.state)" :title="'qBittorrent: ' + (item.state || 'unknown')"/><Badge :state="bindingStatus(current, item)"/></div></div>
        <dl class="binding-meta">
          <dt>{{ tx('Client state','В клиенте') }}</dt><dd>{{ label(torrentState(item.state)) }} · <code>{{ item.state || 'unknown' }}</code>
            <small class="state-time" :class="{stale: ['offline','auth_error'].includes(item.client_health)}">{{ ['offline','auth_error'].includes(item.client_health) ? tx('Last known (client unavailable), read','Последнее известное (клиент недоступен), прочитано') : tx('Read','Прочитано') }} {{ time(item.state_at) }}</small></dd>
          <dt>Info hash</dt><dd class="mono">{{ item.active_hash || '—' }}</dd>
          <dt>{{ tx('Category','Категория') }}</dt><dd>{{ item.snapshot.category || '—' }}</dd>
          <dt>{{ tx('Tags','Метки') }}</dt><dd>{{ item.snapshot.tags?.join(', ') || '—' }}</dd>
          <dt>{{ tx('Save path','Путь') }}</dt><dd class="mono">{{ item.snapshot.save_path || '—' }}</dd>
          <dt>{{ tx('Progress','Прогресс') }}</dt><dd><span v-if="item.snapshot.progress != null" class="progress" role="progressbar" :aria-valuenow="Math.floor(100 * item.snapshot.progress)" aria-valuemin="0" aria-valuemax="100"><i :style="{width: 100 * item.snapshot.progress + '%'}"></i></span>{{ percent(item.snapshot.progress) }} · {{ size(item.snapshot.size ?? undefined) }}</dd>
          <dt>{{ tx('Speed','Скорость') }}</dt><dd>↓ {{ speed(item.snapshot.dlspeed) }} · ↑ {{ speed(item.snapshot.upspeed) }}</dd>
          <dt>{{ tx('Seeds / peers','Сиды / пиры') }}</dt><dd>{{ item.snapshot.seeds ?? '—' }} / {{ item.snapshot.peers ?? '—' }}<template v-if="item.snapshot.ratio != null"> · {{ tx('ratio','рейтинг') }} {{ item.snapshot.ratio.toFixed(2) }}</template></dd>
          <dt>{{ tx('Tracker check','Проверка трекера') }}</dt><dd>{{ time(item.observed_at) }}</dd>
          <dt>{{ tx('Next check','Следующий') }}</dt><dd>{{ time(item.next_check) }}</dd>
        </dl>
        <div class="binding-actions">
          <RouterLink class="button secondary" :to="{path:'/updates', query:{binding:item.id}}"><Icon name="clock"/>{{ tx('History','История') }}</RouterLink>
          <template v-if="session.canWrite">
            <button class="button" :disabled="busy || !item.enabled" @click="queue(item,'check')"><Icon name="updates"/>{{ tx('Check','Проверить') }}</button>
            <button class="button" :disabled="busy || !item.enabled || !item.active_hash" :title="tx('Under the automatic policy the verified replacement runs immediately; otherwise it waits for approval.','При политике «Автоматически» проверенная замена выполняется сразу, иначе ждёт подтверждения.')" @click="queue(item,'plan-update')"><Icon name="play"/>{{ tx('Plan update','План замены') }}</button>
            <button v-if="!item.active_hash && item.state === 'missing'" class="button" :disabled="busy" @click="install(item)">{{ tx('Install missing','Установить') }}</button>
            <button class="button secondary" :disabled="busy" @click="editBinding(item)"><Icon name="edit"/>{{ tx('Edit','Изменить') }}</button>
            <button class="button secondary danger" :disabled="busy" @click="unlink(item)">{{ tx('Unlink','Отвязать') }}</button>
          </template>
        </div>
      </section>
    </div>
  </Modal>
  <Modal v-if="modal === 'binding' && current" :title="binding ? tx('Edit assignment','Изменить назначение') : tx('Assign client','Назначить клиента')" @close="open('detail')">
    <form class="dialog-body" @submit.prevent="saveBinding">
      <label class="field"><span>{{ tx('Download client','Клиент загрузки') }}</span><select v-model="bindingDraft.client" required :disabled="!!binding">
        <option value="">{{ tx('Select client','Выберите клиента') }}</option>
        <option v-for="client in binding ? clients : available" :key="client.id" :value="client.id">{{ client.name }}</option>
      </select></label>
      <label class="field"><span>Info hash</span><input v-model="bindingDraft.active_hash" maxlength="64" :placeholder="tx('Automatic match if blank','Автопоиск, если пусто')"></label>
      <label class="field"><span>{{ tx('Policy','Политика') }}</span><select v-model="bindingDraft.policy"><option v-for="value in policies" :key="value" :value="value">{{ value ? label(value) : tx('Inherit','Наследовать') }}</option></select></label>
      <div class="form-grid">
        <label class="field"><span>{{ tx('Interval, minutes','Интервал, минуты') }}</span><input v-model.number="bindingDraft.interval" type="number" min="1" max="10080"></label>
        <label class="field"><span>Cron</span><input v-model="bindingDraft.cron" placeholder="*/10 * * * *"></label>
      </div>
      <label class="toggle-row"><span><strong>{{ tx('Monitor this assignment','Отслеживать назначение') }}</strong><small>{{ tx('Only this client is affected.', 'Затрагивает только этот клиент.') }}</small></span><input v-model="bindingDraft.enabled" class="switch" type="checkbox"></label>
      <p v-if="dialogError" class="problem" role="alert">{{ dialogError }}</p>
      <div class="form-actions"><button class="button secondary" type="button" @click="open('detail')">{{ tx('Back','Назад') }}</button><button class="button primary" :disabled="busy">{{ tx('Save assignment','Сохранить назначение') }}</button></div>
    </form>
  </Modal>
  <Modal v-if="modal === 'install' && binding" :title="tx('Plan installation','Запланировать установку')" @close="open('detail')">
    <form class="dialog-body" @submit.prevent="queue(binding, 'install', {save_path:installDraft.save_path,category:installDraft.category,tags:installDraft.tags.split(',').map(x => x.trim()).filter(Boolean)})">
      <label class="field"><span>{{ tx('Absolute client download path','Абсолютный путь на клиенте') }}</span><input v-model="installDraft.save_path" required></label>
      <label class="field"><span>{{ tx('Category','Категория') }}</span><input v-model="installDraft.category"></label>
      <label class="field"><span>{{ tx('Tags, separated by commas','Метки через запятую') }}</span><input v-model="installDraft.tags"></label>
      <p v-if="dialogError" class="problem" role="alert">{{ dialogError }}</p>
      <div class="form-actions"><button class="button secondary" type="button" @click="open('detail')">{{ tx('Back','Назад') }}</button><button class="button primary" :disabled="busy">{{ tx('Create plan','Создать план') }}</button></div>
    </form>
  </Modal>
  <Modal v-if="modal === 'import'" wide :title="tx('Import from qBittorrent','Импорт из qBittorrent')" @close="open(null)">
    <div class="dialog-body">
      <div class="form-grid">
        <label class="field"><span>{{ tx('Client','Клиент') }}</span><select v-model="importClient" @change="preview = undefined; checked = []; importSearch && searchImport()"><option value="">{{ tx('Select client','Выберите клиента') }}</option><option v-for="client in clients" :key="client.id" :value="client.id" :disabled="!client.enabled">{{ client.name }}</option></select></label>
        <button class="button import-preview" :disabled="busy || loading || !importClient" @click="previewImport()">{{ tx('Preview','Предпросмотр') }}</button>
      </div>
      <label class="field"><span>{{ tx('Search by name or info hash','Поиск по названию или info hash') }}</span>
        <input v-model="importSearch" type="search" maxlength="200" :disabled="!importClient" :placeholder="tx('Start typing…','Начните вводить…')" @input="searchImport" @keydown.enter.prevent="previewImport()"></label>
      <label class="toggle-row"><span><strong>{{ tx('Show stopped torrents','Показывать остановленные') }}</strong>
        <small v-if="preview && !showStopped && preview.hidden_stopped">{{ tx('Hidden stopped torrents: ','Скрыто остановленных: ') }}{{ preview.hidden_stopped }}</small></span>
        <input v-model="showStopped" class="switch" type="checkbox" :disabled="busy || loading" @change="preview && previewImport()"></label>
      <p v-if="dialogError" class="problem" role="alert">{{ dialogError }}</p>
      <p v-if="loading" role="status"><small>{{ tx('Searching…','Поиск…') }}</small></p>
      <fieldset v-if="preview" class="check-list">
        <legend>{{ tx('Torrents on client','Торренты на клиенте') }} · {{ preview.total }}</legend>
        <p v-if="!preview.items.length">{{ importSearch.trim() ? tx('Nothing matches the search.','Ничего не найдено.') : tx('No torrents to show.','Нет торрентов для показа.') }}</p>
        <label v-for="item in preview.items" :key="item.hash">
          <input v-model="checked" :value="item.hash" type="checkbox" :disabled="item.topics.length !== 1">
          <span>{{ item.name }}</span><small>{{ item.topics.map(ref => ref.tracker_name + ' #' + ref.external_id).join(', ') || tx('No topic URL','Ссылка не найдена') }}</small>
        </label>
      </fieldset>
      <div v-if="preview" class="form-actions">
        <button class="button secondary" :disabled="busy || loading || preview.offset === 0" @click="previewImport(Math.max(0, preview.offset - 15))">{{ tx('Previous','Назад') }}</button>
        <button class="button secondary" :disabled="busy || loading || preview.next === null" @click="preview.next !== null && previewImport(preview.next)">{{ tx('Next','Далее') }}</button>
        <button class="button primary" :disabled="busy || loading || !checked.length" @click="commitImport">{{ tx('Import selected','Импортировать выбранные') }}</button>
      </div>
    </div>
  </Modal>
</template>
