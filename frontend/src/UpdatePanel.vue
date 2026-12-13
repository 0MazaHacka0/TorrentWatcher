<script setup lang="ts">
import {computed, onMounted, onUnmounted, ref} from 'vue';
import Badge from './Badge.vue';
import Icon from './Icon.vue';
import Pipeline from './Pipeline.vue';
import {api} from './api';
import type {Job, Page, Settings} from './api';
import {label, problem, time, tx} from './state';

const jobs = ref<Job[]>([]);
const settings = ref<Settings>();
const error = ref('');
/* Show the most recent job that reached a replacement stage; plain tracker checks have none. */
const job = computed(() => jobs.value.find(item => item.stage) ?? jobs.value[0]);
const policy = computed(() => settings.value?.remove_old
  ? tx('Remove the previous entry after verification', 'Удалять старую запись после проверки')
  : tx('Keep the previous torrent stopped', 'Оставлять старую раздачу остановленной'));

async function load() {
  try {
    const [page, config] = await Promise.all([api<Page<Job>>('jobs?page_size=20'), api<Settings>('settings')]);
    jobs.value = page.results;
    settings.value = config;
    error.value = '';
  } catch (e) { error.value = problem(e); }
}
let timer: ReturnType<typeof setInterval>;
onMounted(() => { void load(); timer = setInterval(() => { if (!document.hidden) void load(); }, 12000); });
onUnmounted(() => clearInterval(timer));
</script>

<template>
  <section class="panel simulator" aria-labelledby="pipeline-heading">
    <div class="panel-heading"><div class="sim-heading"><span class="glyph metric-icon amber"><Icon name="updates"/></span>
      <div><h2 id="pipeline-heading">{{ tx('Update workflow','Процесс замены') }}</h2><p>{{ tx('Latest replacement and its verified stages.', 'Последняя замена и пройденные проверки.') }}</p></div></div></div>
    <div class="sim-body">
      <p v-if="error" class="problem" role="alert">{{ error }}</p>
      <div v-if="job" class="pipeline-job">
        <span><strong>{{ job.topic_title || label(job.kind) }}</strong><small>{{ job.client_name }} · {{ time(job.updated_at) }}</small></span>
        <Badge :state="job.state"/>
      </div>
      <p v-else-if="!error" class="subtle">{{ tx('No replacement has run yet. Stages appear after the first plan.', 'Замен ещё не было. Этапы появятся после первого плана.') }}</p>
      <Pipeline :job="job?.stage ? job : undefined"/>
      <RouterLink class="policy-link" to="/settings"><Icon name="shield"/><span>{{ policy }}</span><Icon name="caret"/></RouterLink>
      <RouterLink class="button primary wide" :to="job ? {path:'/updates', query:{job: job.id}} : '/updates'">
        <Icon name="play"/>{{ job?.state === 'awaiting_approval' ? tx('Review and approve','Проверить и подтвердить') : tx('Open updates','Открыть обновления') }}
      </RouterLink>
    </div>
  </section>
</template>
