<script setup lang="ts">
import {onMounted, ref} from 'vue';
import {api} from './api';
import type {Fallback, Indexer, Prowlarr, Settings, Telegram} from './api';
import Badge from './Badge.vue';
import Icon from './Icon.vue';
import {announce, label, preferences, problem, tx, useSession} from './state';

const props = defineProps<{page: 'indexers' | 'settings' | 'notifications'}>();
const session = useSession();
const prowlarr = ref<Prowlarr>();
const fallback = ref<Fallback>();
const telegram = ref<Telegram>();
const settings = ref<Settings>();
const indexers = ref<Indexer[]>([]);
const topics = ref('');
const trackers = ref('');
const auxiliary = ref('');
const error = ref('');
const busy = ref(false);
const policyModes: {value: 'notify_only' | 'manual' | 'auto' | 'disabled'; detail: [string, string]}[] = [
  {value: 'notify_only', detail: ['Record the issue and notify; never change the client.', 'Записать и уведомить; клиент не изменяется.']},
  {value: 'manual', detail: ['Prepare a verified plan and wait for your approval.', 'Подготовить проверенный план и ждать подтверждения.']},
  {value: 'auto', detail: ['Apply a verified replacement without asking.', 'Применять проверенную замену без запроса.']},
  {value: 'disabled', detail: ['Do not plan replacements.', 'Не планировать замены.']},
];
const events = ['NOT_REGISTERED','APPROVAL','UPDATED','FAILED','UNCERTAIN','CLIENT_OFFLINE','CLIENT_RESTORED','SOURCE_ERROR','CLEANUP_PENDING'];
const eventNames: Record<string,[string,string]> = {
  NOT_REGISTERED:['Not Registered confirmed','Подтверждён Not Registered'], APPROVAL:['Approval requested','Требуется подтверждение'],
  UPDATED:['Replacement verified','Замена проверена'], FAILED:['Update failed','Ошибка обновления'],
  UNCERTAIN:['Reconciliation required','Требуется сверка'], CLIENT_OFFLINE:['Client unavailable','Клиент недоступен'],
  CLIENT_RESTORED:['Client available again','Клиент снова доступен'], SOURCE_ERROR:['Source error','Ошибка источника'],
  CLEANUP_PENDING:['Previous entry needs review','Требуется проверка старой записи'],
};

onMounted(async () => {
  try {
    if (props.page === 'indexers') {
      [prowlarr.value, fallback.value] = await Promise.all([api<Prowlarr>('sources/prowlarr'),api<Fallback>('sources/rutracker')]);
      if (prowlarr.value.has_key && prowlarr.value.base_url) {
        indexers.value = (await api<{items:Indexer[]}>('sources/prowlarr/indexers')).items;
      }
    } else if (props.page === 'notifications') telegram.value = await api<Telegram>('notifications/telegram');
    else {
      settings.value = await api<Settings>('settings');
      topics.value = settings.value.topic_hosts.join(', ');
      trackers.value = settings.value.announce_hosts.join(', ');
      auxiliary.value = settings.value.auxiliary_hosts.join(', ');
    }
  } catch (e) { error.value = problem(e); }
});
async function change(task: () => Promise<void>) {
  if (busy.value) return;
  busy.value = true;
  error.value = '';
  try { await task(); }
  catch (e) { error.value = problem(e); }
  finally { busy.value = false; }
}
function saveProwlarr(test = false) {
  void change(async () => {
    if (!prowlarr.value) return;
    prowlarr.value = await api<Prowlarr>('sources/prowlarr','PATCH',prowlarr.value);
    if (test) {
      indexers.value = (await api<{items:Indexer[]}>('sources/prowlarr/test','POST')).items;
      announce(tx('Prowlarr connected. Indexers loaded.', 'Prowlarr подключён. Индексаторы загружены.'));
    } else announce(tx('Prowlarr settings saved.', 'Настройки Prowlarr сохранены.'));
  });
}
function saveFallback() {
  void change(async () => {
    fallback.value = await api<Fallback>('sources/rutracker','PATCH',fallback.value);
    announce(tx('Fallback settings saved.', 'Настройки резервного источника сохранены.'));
  });
}
function saveTelegram() {
  void change(async () => {
    if (!telegram.value) return;
    telegram.value = await api<Telegram>('notifications/telegram','PATCH',{...telegram.value,thread_id:telegram.value.thread_id || null});
    announce(tx('Telegram settings saved.', 'Настройки Telegram сохранены.'));
  });
}
function testTelegram() {
  void change(async () => {
    await api('notifications/telegram/test','POST');
    announce(tx('Test message queued. Check the activity log.', 'Тестовое сообщение в очереди. Проверьте журнал.'));
  });
}
function saveSettings() {
  void change(async () => {
    if (!settings.value) return;
    const split = (list: string) => list.split(',').map(value => value.trim()).filter(Boolean);
    settings.value = await api<Settings>('settings','PATCH',{...settings.value,topic_hosts:split(topics.value),announce_hosts:split(trackers.value),auxiliary_hosts:split(auxiliary.value)});
    announce(tx('Settings saved.', 'Настройки сохранены.'));
  });
}
</script>
<template>
  <div class="page-heading"><div>
    <h1>{{ page === 'indexers' ? tx('Indexers','Индексаторы') : page === 'notifications' ? tx('Notifications','Уведомления') : tx('Settings','Настройки') }}</h1>
    <p v-if="page === 'indexers'">{{ tx('Choose where TorrentWatcher looks up a replacement for the exact RuTracker topic.', 'Выберите, где TorrentWatcher ищет замену по точному ID темы RuTracker.') }}</p>
    <p v-else-if="page === 'notifications'">{{ tx('Send selected events through a Telegram bot.', 'Отправляйте выбранные события через Telegram-бота.') }}</p>
    <p v-else>{{ tx('Choose the replacement policy, check schedule and allowed trackers.', 'Политика замены, расписание проверок и разрешённые трекеры.') }}</p>
  </div></div>
  <p v-if="error" class="problem" role="alert">{{ error }}</p>

  <div v-if="page === 'indexers'" class="form-stack">
    <section v-if="prowlarr" class="panel form-panel">
      <div class="panel-heading"><div class="sim-heading"><span class="glyph metric-icon amber"><Icon name="indexers"/></span>
        <div><h2>Prowlarr</h2><p>{{ tx('Select a RuTracker indexer with proxied downloads enabled.', 'Выберите индексатор RuTracker с проксированием загрузок.') }}</p></div></div>
        <Badge :state="prowlarr.enabled ? 'enabled' : 'disabled'"/></div>
      <form class="form-body" @submit.prevent="saveProwlarr()">
        <label class="toggle-row"><span><strong>{{ tx('Enable Prowlarr','Включить Prowlarr') }}</strong><small>{{ tx('First choice when searching for a replacement.', 'Основной источник при поиске замены.') }}</small></span><input v-model="prowlarr.enabled" class="switch" type="checkbox"></label>
        <label class="field"><span>{{ tx('Base URL','Базовый URL') }}</span><input v-model="prowlarr.base_url" type="url" placeholder="http://prowlarr:9696"></label>
        <label class="field"><span>{{ tx('API key','API-ключ') }}</span><input v-model="prowlarr.api_key" type="password" autocomplete="new-password" :placeholder="prowlarr.has_key ? tx('Already saved','Уже сохранён') : ''"></label>
        <div class="form-grid">
          <label class="field"><span>{{ tx('Indexer','Индексатор') }}</span><select v-if="indexers.length" v-model.number="prowlarr.indexer_id">
              <option :value="0">{{ tx('Select indexer','Выберите индексатор') }}</option>
              <option v-for="item in indexers" :key="item.id" :value="item.id" :disabled="!item.enabled || item.redirect">{{ item.name }} · {{ item.id }}{{ item.redirect ? ' · redirect' : '' }}</option>
            </select>
            <input v-else v-model.number="prowlarr.indexer_id" type="number" min="0" :placeholder="tx('Indexer ID','ID индексатора')">
          </label>
          <label class="field"><span>{{ tx('Timeout, seconds','Таймаут, секунды') }}</span><input v-model.number="prowlarr.timeout" type="number" min="2" max="60" required></label>
        </div>
        <label class="toggle-row"><span><strong>{{ tx('Verify TLS certificate','Проверять TLS-сертификат') }}</strong></span><input v-model="prowlarr.tls_verify" class="switch" type="checkbox"></label>
        <div class="form-actions">
          <button class="button secondary" type="button" :disabled="busy" @click="saveProwlarr(true)"><Icon name="activity"/>{{ tx('Save and test connection','Сохранить и проверить') }}</button>
          <button class="button primary" :disabled="busy">{{ tx('Save settings','Сохранить настройки') }}</button>
        </div>
      </form>
    </section>
    <section v-if="fallback" class="panel form-panel">
      <div class="panel-heading"><div class="sim-heading"><span class="glyph metric-icon blue"><Icon name="shield"/></span>
        <div><h2>{{ tx('RuTracker fallback','Резервный RuTracker') }}</h2><p>{{ tx('Use your authorized RuTracker session when Prowlarr has no result.', 'Используйте свою авторизованную сессию RuTracker, когда Prowlarr не находит тему.') }}</p></div></div>
        <Badge :state="fallback.enabled ? 'enabled' : 'disabled'"/></div>
      <form class="form-body" @submit.prevent="saveFallback">
        <label class="toggle-row"><span><strong>{{ tx('Enable direct fallback','Включить прямой резервный запрос') }}</strong><small>{{ tx('Used only when Prowlarr cannot establish the topic.', 'Используется, только если Prowlarr не подтвердил тему.') }}</small></span><input v-model="fallback.enabled" class="switch" type="checkbox"></label>
        <label class="field"><span>{{ tx('Approved domain','Разрешённый домен') }}</span><input v-model="fallback.host" required></label>
        <label class="field"><span>Cookie</span><input v-model="fallback.cookie" type="password" autocomplete="new-password" :placeholder="fallback.has_cookie ? tx('Already saved','Уже сохранена') : ''"></label>
        <div class="form-actions"><button class="button primary" :disabled="busy">{{ tx('Save settings','Сохранить настройки') }}</button></div>
      </form>
    </section>
  </div>

  <section v-if="page === 'notifications' && telegram" class="panel form-panel">
    <div class="panel-heading"><div class="sim-heading"><span class="glyph metric-icon blue"><Icon name="notifications"/></span>
      <div><h2>Telegram</h2><p>{{ tx('Messages never include secrets or passkeys.', 'Сообщения не содержат секретов и passkey.') }}</p></div></div>
      <Badge :state="telegram.enabled ? 'enabled' : 'disabled'"/></div>
    <form class="form-body" @submit.prevent="saveTelegram">
      <label class="toggle-row"><span><strong>{{ tx('Enable notifications','Включить уведомления') }}</strong></span><input v-model="telegram.enabled" class="switch" type="checkbox"></label>
      <label class="field"><span>{{ tx('Bot token','Токен бота') }}</span><input v-model="telegram.token" type="password" autocomplete="new-password" :placeholder="telegram.has_token ? tx('Already saved','Уже сохранён') : ''"></label>
      <div class="form-grid">
        <label class="field"><span>Chat ID</span><input v-model="telegram.chat_id" inputmode="numeric"></label>
        <label class="field"><span>Thread ID</span><input v-model.number="telegram.thread_id" type="number" min="1"></label>
      </div>
      <fieldset class="check-list"><legend>{{ tx('Notify on','Отправлять уведомления') }}</legend>
        <label v-for="name in events" :key="name"><input v-model="telegram.events" type="checkbox" :value="name"><span>{{ tx(...eventNames[name]) }}</span></label>
      </fieldset>
      <div class="form-actions"><button class="button secondary" type="button" :disabled="busy || !telegram.enabled || !telegram.has_token" @click="testTelegram"><Icon name="play"/>{{ tx('Send test','Отправить тест') }}</button><button class="button primary" :disabled="busy">{{ tx('Save settings','Сохранить настройки') }}</button></div>
    </form>
  </section>

  <div v-if="page === 'settings'" class="form-stack">
    <template v-if="settings && session.admin">
      <section class="panel form-panel">
        <div class="panel-heading"><div class="sim-heading"><span class="glyph metric-icon amber"><Icon name="shield"/></span>
          <div><h2>{{ tx('Replacement policy','Политика замены') }}</h2><p>{{ tx('Defaults for topics and client assignments without their own policy.', 'Для тем и назначений без собственной политики.') }}</p></div></div></div>
        <form class="form-body" @submit.prevent="saveSettings">
          <fieldset><legend class="field-legend">{{ tx('When the tracker confirms Not Registered','Когда трекер подтвердил Not Registered') }}</legend>
            <label v-for="mode in policyModes" :key="mode.value" class="policy-option"><input v-model="settings.policy" type="radio" name="policy" :value="mode.value" :disabled="busy">
              <span><strong>{{ label(mode.value) }}</strong><small>{{ tx(...mode.detail) }}</small></span></label>
          </fieldset>
          <fieldset><legend class="field-legend">{{ tx('After a verified replacement','После проверенной замены') }}</legend>
            <label class="policy-option"><input v-model="settings.remove_old" type="radio" name="remove_old" :value="false" :disabled="busy">
              <span><strong>{{ tx('Keep the previous torrent stopped','Оставлять старую раздачу остановленной') }}</strong><small>{{ tx('The original qBittorrent entry stays available, stopped.', 'Старая запись в qBittorrent остаётся на паузе.') }}</small></span></label>
            <label class="policy-option"><input v-model="settings.remove_old" type="radio" name="remove_old" :value="true" :disabled="busy">
              <span><strong>{{ tx('Remove the previous torrent entry','Удалять старую запись') }}</strong><small>{{ tx('Removes only the entry after verification. Downloaded files are always kept.', 'Удаляется только запись после проверки. Скачанные файлы всегда сохраняются.') }}</small></span></label>
          </fieldset>
          <label class="toggle-row"><span><strong>{{ tx('Ignore path overlap with stopped torrents of the same topic','Игнорировать пересечение путей с остановленными раздачами той же темы') }}</strong>
            <small>{{ tx('A torrent whose comment links to the same tracker topic and that is stopped does not block the update. Active torrents and torrents of other topics still block it. Do not start such a torrent while the update runs.', 'Остановленная раздача, у которой в комментарии ссылка на ту же тему трекера, не блокирует обновление. Активные раздачи и раздачи других тем по-прежнему блокируют. Не запускайте такую раздачу во время обновления.') }}</small></span>
            <input v-model="settings.ignore_stopped_topic_overlap" class="switch" type="checkbox" :disabled="busy"></label>
          <label class="toggle-row"><span><strong>{{ tx('Start the replacement after verification','Запускать замену после проверки') }}</strong>
            <small>{{ tx('Also start it when the previous torrent was stopped. Off: a stopped torrent is replaced by a stopped one.', 'Запускать и тогда, когда старая раздача была остановлена. Если выключено, остановленная раздача заменяется остановленной.') }}</small></span>
            <input v-model="settings.start_after_verify" class="switch" type="checkbox" :disabled="busy"></label>
          <label class="toggle-row"><span><strong>{{ tx('Apply file layout changes automatically','Применять изменения состава файлов автоматически') }}</strong>
            <small>{{ tx('Automatic policy only. Updates that remove, rename or resize existing files run without approval. Resized files are rewritten in place, and files that keep their path and size but fail the recheck are downloaded again. The previous torrent will no longer verify them; it is kept stopped.', 'Только для политики «Автоматически». Обновления, которые удаляют, переименовывают или меняют размер существующих файлов, выполняются без подтверждения. Файлы с изменённым размером перезаписываются на месте, а файлы с прежними путём и размером, не прошедшие проверку, скачиваются заново. Старая раздача больше не пройдёт их проверку и остаётся остановленной.') }}</small>
            <small v-if="settings.auto_layout_changes" class="problem">{{ tx('Make sure you have a backup: overwritten data cannot be restored.', 'Убедитесь, что есть резервная копия: перезаписанные данные не восстановить.') }}</small></span>
            <input v-model="settings.auto_layout_changes" class="switch" type="checkbox" :disabled="busy"></label>
          <div class="form-actions"><button class="button primary" :disabled="busy">{{ tx('Save policy','Сохранить политику') }}</button></div>
        </form>
      </section>
      <section class="panel form-panel">
        <div class="panel-heading"><div class="sim-heading"><span class="glyph metric-icon teal"><Icon name="clock"/></span>
          <div><h2>{{ tx('Monitoring schedule','Расписание проверок') }}</h2><p>{{ tx('How often trackers are checked and how long events are kept.', 'Как часто проверяются трекеры и сколько хранится журнал.') }}</p></div></div></div>
        <form class="form-body" @submit.prevent="saveSettings">
          <label class="toggle-row"><span><strong>{{ tx('Read topic data from the tracker','Получать данные тем с трекера') }}</strong>
            <small>{{ tx('Whether the topic is found and when its torrent was registered, through the Prowlarr indexer search once per tracker check interval. Informational only; it never starts an update.', 'Найдена ли тема и когда обновлена раздача: поиск через индексатор Prowlarr раз в интервал проверки трекера. Только для информации, замену не запускает.') }}</small></span>
            <input v-model="settings.tracker_info_enabled" class="switch" type="checkbox"></label>
          <label class="toggle-row"><span><strong>{{ tx('Run scheduled checks','Проверки по расписанию') }}</strong><small>{{ tx('Manual checks stay available when this is off.', 'Ручные проверки доступны и при отключении.') }}</small></span><input v-model="settings.checks_enabled" class="switch" type="checkbox"></label>
          <div class="form-grid">
            <label class="field"><span>{{ tx('Tracker check, minutes','Проверка трекера, минуты') }}</span><input v-model.number="settings.check_minutes" type="number" min="1" max="10080" required></label>
            <label class="field"><span>{{ tx('Client state refresh, minutes','Обновление состояний из клиентов, минуты') }}</span><input v-model.number="settings.sync_minutes" type="number" min="1" max="1440" required></label>
            <label class="field"><span>{{ tx('Confirmation checks','Подтверждающих проверок') }}</span><input v-model.number="settings.confirmation_checks" type="number" min="1" max="5" required></label>
            <label class="field"><span>{{ tx('IANA time zone','Часовой пояс IANA') }}</span><input v-model="settings.timezone" required></label>
            <label class="field"><span>{{ tx('Log retention, days','Хранение журнала, дни') }}</span><input v-model.number="settings.log_retention_days" type="number" min="1" max="365" required></label>
          </div>
          <div class="form-actions"><button class="button primary" :disabled="busy">{{ tx('Save schedule','Сохранить расписание') }}</button></div>
        </form>
      </section>
      <section class="panel form-panel">
        <div class="panel-heading"><div class="sim-heading"><span class="glyph metric-icon blue"><Icon name="link"/></span>
          <div><h2>{{ tx('Allowed domains','Разрешённые домены') }}</h2><p>{{ tx('Each domain includes its subdomains. Enter bare names, comma-separated.', 'Каждый домен включает свои поддомены. Вводите имена через запятую, без схемы и порта.') }}</p></div></div></div>
        <form class="form-body" @submit.prevent="saveSettings">
          <label class="field"><span>{{ tx('Additional topic domains','Дополнительные домены тем') }}</span><input v-model="topics" placeholder="mirror.example"></label>
          <div class="domain-list">
            <strong>{{ tx('RuTracker tracker domains','Домены трекеров RuTracker') }}</strong>
            <div class="chips"><code v-for="host in settings.allowed_announce_domains" :key="host" class="chip">{{ host }}</code></div>
            <small>{{ tx('They decide the tracker status. t-ru.org covers bt.t-ru.org, bt2.t-ru.org, bt3.t-ru.org, bt4.t-ru.org.', 'Определяют статус раздачи. t-ru.org покрывает bt.t-ru.org, bt2.t-ru.org, bt3.t-ru.org, bt4.t-ru.org.') }}</small>
          </div>
          <label class="field"><span>{{ tx('Additional tracker domains','Дополнительные домены трекеров') }}</span><input v-model="trackers" placeholder="tracker.example"></label>
          <div class="domain-list">
            <strong>{{ tx('Auxiliary trackers','Вспомогательные трекеры') }}</strong>
            <div class="chips"><code v-for="host in settings.allowed_auxiliary_hosts" :key="host" class="chip">{{ host }}</code></div>
            <small>{{ tx('Permitted in a replacement file next to RuTracker trackers but ignored for the tracker status.', 'Допускаются в файле замены рядом с трекерами RuTracker, но не влияют на статус раздачи.') }}</small>
          </div>
          <label class="field"><span>{{ tx('Additional auxiliary trackers','Дополнительные вспомогательные трекеры') }}</span><input v-model="auxiliary" placeholder="retracker.example"></label>
          <div class="form-actions"><button class="button primary" :disabled="busy">{{ tx('Save domains','Сохранить домены') }}</button></div>
        </form>
      </section>
    </template>
    <section class="panel form-panel">
      <div class="panel-heading"><div class="sim-heading"><span class="glyph metric-icon amber"><Icon name="palette"/></span>
        <div><h2>{{ tx('Appearance','Оформление') }}</h2><p>{{ tx('Stored in this browser only.', 'Сохраняется только в этом браузере.') }}</p></div></div></div>
      <div class="form-body form-grid">
        <label class="field"><span>{{ tx('Theme','Тема') }}</span><select v-model="preferences.theme.value"><option value="dark">{{ tx('Dark','Тёмная') }}</option><option value="light">{{ tx('Light','Светлая') }}</option><option value="system">{{ tx('System','Системная') }}</option></select></label>
        <label class="field"><span>{{ tx('Language','Язык') }}</span><select v-model="preferences.locale.value"><option value="en">English</option><option value="ru">Русский</option></select></label>
      </div>
    </section>
  </div>
</template>
