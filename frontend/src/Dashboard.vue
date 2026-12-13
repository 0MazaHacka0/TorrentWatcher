<script setup lang="ts">
import {onMounted, onUnmounted, ref} from 'vue';
import {useRouter} from 'vue-router';
import Icon from './Icon.vue';
import Badge from './Badge.vue';
import TopicTable from './TopicTable.vue';
import UpdatePanel from './UpdatePanel.vue';
import {api} from './api';
import type {Stats, Topic} from './api';
import {announce, problem, time, tx, useSession} from './state';

const session = useSession();
const router = useRouter();
const stats = ref<Stats>();
const error = ref('');
const busy = ref(false);
async function load() {
  try { stats.value = await api<Stats>('dashboard'); error.value = ''; }
  catch (e) { error.value = problem(e); }
}
async function check() {
  busy.value = true;
  try {
    const value = await api<{queued: number}>('checks', 'POST');
    announce(tx('Queued client checks: ', 'Проверок в очереди: ') + value.queued);
    await load();
  } catch (e) { error.value = problem(e); }
  finally { busy.value = false; }
}
function open(topic: Topic) { void router.push({path: '/torrents', query: {open: topic.id}}); }
let timer: ReturnType<typeof setInterval>;
onMounted(() => { void load(); timer = setInterval(() => { if (!document.hidden) void load(); }, 12000); });
onUnmounted(() => clearInterval(timer));
</script>

<template>
  <div class="page-heading">
    <div><h1>{{ tx('Overview','Обзор') }}</h1><p>{{ tx('Monitor torrent health and verified replacement workflows.', 'Состояние раздач и проверенные замены.') }}</p></div>
    <div v-if="session.canWrite" class="heading-actions">
      <button class="button" :disabled="busy || !stats?.assignments" @click="check"><Icon name="updates"/>{{ tx('Check all','Проверить все') }}</button>
      <RouterLink class="button primary" :to="{path:'/torrents', query:{add:'1'}}"><Icon name="plus"/>{{ tx('Add topic','Добавить тему') }}</RouterLink>
    </div>
  </div>
  <p v-if="error" class="problem" role="alert">{{ error }}</p>
  <div v-if="stats" class="metrics">
    <RouterLink class="metric panel" to="/torrents">
      <span class="metric-label"><span class="glyph metric-icon amber"><Icon name="torrents"/></span>{{ tx('Monitored topics','Отслеживаемые темы') }}</span>
      <span class="metric-value">{{ stats.topics }}</span>
      <span class="metric-caption">{{ stats.assignments }} {{ tx('client assignments','назначений клиентам') }}</span>
    </RouterLink>
    <RouterLink class="metric panel" :to="{path:'/torrents', query:{status:'not_registered'}}">
      <span class="metric-label"><span class="glyph metric-icon red"><Icon name="alert"/></span>{{ tx('Needs attention','Требуют внимания') }}</span>
      <span class="metric-value">{{ stats.needs_attention }}</span>
      <span class="metric-caption">{{ tx('Not Registered, mixed or unreachable','Not Registered, разные ответы или недоступен') }}</span>
    </RouterLink>
    <RouterLink class="metric panel" to="/updates">
      <span class="metric-label"><span class="glyph metric-icon teal"><Icon name="circleCheck"/></span>{{ tx('Successful updates','Успешные замены') }}</span>
      <span class="metric-value">{{ stats.updated }}</span>
      <span class="metric-caption">{{ stats.approvals }} {{ tx('awaiting approval','ожидают подтверждения') }}</span>
    </RouterLink>
    <RouterLink class="metric panel" :to="session.admin ? '/clients' : '/torrents'">
      <span class="metric-label"><span class="glyph metric-icon blue"><Icon name="clients"/></span>{{ tx('Clients online','Клиенты онлайн') }}</span>
      <span class="metric-value">{{ stats.online }}<span class="total"> / {{ stats.clients }}</span></span>
      <span class="metric-caption">{{ tx('qBittorrent instances','Экземпляры qBittorrent') }}</span>
    </RouterLink>
  </div>
  <p v-if="stats?.uncertain" class="notice"><RouterLink to="/updates">{{ stats.uncertain }} {{ tx('jobs require review','задач требуют проверки') }}</RouterLink></p>
  <div class="dashboard-grid">
    <TopicTable compact @open="open"/>
    <UpdatePanel/>
  </div>
  <section v-if="stats" class="panel log-panel" aria-labelledby="logs-heading">
    <div class="panel-heading">
      <div><h2 id="logs-heading">{{ tx('Recent activity','Последние события') }}</h2><p>{{ tx('Tracker responses, client checks and update results.', 'Ответы трекеров, проверки клиентов и результаты замен.') }} {{ tx('Worker heartbeat','Обработчик отвечал') }} {{ time(stats.worker_seen) }}.</p></div>
      <RouterLink class="quiet-link" to="/activity">{{ tx('View logs','Открыть журнал') }}</RouterLink>
    </div>
    <div class="table-scroll"><table>
      <thead><tr><th scope="col">{{ tx('Time','Время') }}</th><th scope="col">{{ tx('Level','Уровень') }}</th><th scope="col">{{ tx('Source','Источник') }}</th><th scope="col">{{ tx('Event','Событие') }}</th></tr></thead>
      <tbody>
        <tr v-for="entry in stats.recent" :key="entry.id">
          <td class="log-time"><time :datetime="entry.created_at">{{ time(entry.created_at) }}</time></td><td><Badge :state="entry.level"/></td>
          <td class="log-source">{{ entry.source }}</td>
          <td class="log-message">{{ entry.message }}<small v-if="entry.topic">{{ entry.topic }} · {{ entry.client }}</small></td>
        </tr>
        <tr v-if="!stats.recent.length"><td class="empty" colspan="4">{{ tx('Activity appears after the first client check.', 'События появятся после первой проверки клиента.') }}</td></tr>
      </tbody>
    </table></div>
  </section>
</template>
