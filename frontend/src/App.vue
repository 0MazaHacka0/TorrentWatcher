<script setup lang="ts">
import {computed, onMounted, ref, watchEffect} from 'vue';
import {useRoute} from 'vue-router';
import {useI18n} from 'vue-i18n';
import Button from 'primevue/button';
import Icon from './Icon.vue';
import Modal from './Modal.vue';
import {preferences, problem, toast, tx, useSession} from './state';

const {t} = useI18n();
const session = useSession();
const route = useRoute();
const sections = computed(() => [
  {title: tx('Workspace','Работа'), items: [['overview','/'], ['torrents','/torrents'], ['updates','/updates']]},
  ...(session.admin ? [{title: tx('Integrations','Интеграции'), items: [['clients','/clients'], ['indexers','/indexers'], ['trackers','/trackers'], ['notifications','/notifications']]}] : []),
  {title: tx('System','Система'), items: [['activity','/activity'], ['settings','/settings']]},
]);
const roles: Record<string, [string, string]> = {admin: ['Administrator','Администратор'], operator: ['Operator','Оператор'], viewer: ['Viewer','Наблюдатель']};
const help = ref(false);
watchEffect(() => {
  const page = String(route.name ?? 'overview');
  document.title = (page === 'overview' ? '' : t(page) + ' · ') + 'TorrentWatcher';
});
const name = ref('');
const password = ref('');
const error = ref('');
const busy = ref(false);
onMounted(async () => { try { await session.load(); } catch (e) { error.value = problem(e); } });
async function login() {
  if (busy.value) return;
  busy.value = true;
  error.value = '';
  try {
    await session.authenticate(name.value, password.value);
    password.value = '';
  } catch (e) { error.value = problem(e); }
  finally { busy.value = false; }
}
function skipToMain() {
  const main = document.getElementById('main');
  main?.focus();
  main?.scrollIntoView();
}
async function logout() { try { await session.logout(); } catch (e) { error.value = problem(e); } }
</script>

<template>
  <div v-if="session.current === null" class="login-screen">
    <section class="panel login-card">
      <img src="/mark.svg" width="44" height="44" alt=""><h1>TorrentWatcher</h1>
      <p v-if="error" role="alert" class="problem">{{ error }}</p>
      <p v-else>{{ tx('Connecting to the server…', 'Подключение к серверу…') }}</p>
      <button v-if="error" class="button" @click="session.load">{{ tx('Retry', 'Повторить') }}</button>
    </section>
  </div>
  <div v-else-if="!session.current.authenticated" class="login-screen">
    <form class="panel login-card" @submit.prevent="login">
      <img src="/mark.svg" width="44" height="44" alt=""><h1>TorrentWatcher</h1>
      <p>{{ tx('Sign in to manage torrent updates.', 'Войдите, чтобы управлять обновлениями раздач.') }}</p>
      <label class="field"><span>{{ tx('Username', 'Имя пользователя') }}</span><input v-model="name" autocomplete="username" required autofocus></label>
      <label class="field"><span>{{ tx('Password', 'Пароль') }}</span><input v-model="password" type="password" autocomplete="current-password" required></label>
      <p v-if="error" class="problem" role="alert">{{ error }}</p>
      <Button type="submit" class="button primary wide" :disabled="busy" :label="tx('Sign in','Войти')"/>
    </form>
  </div>
  <template v-else>
    <a class="skip" href="#main" @click.prevent="skipToMain">{{ tx('Skip to content','К содержимому') }}</a>
    <aside class="sidebar">
      <RouterLink class="brand" to="/" aria-label="TorrentWatcher"><img src="/mark.svg" width="37" height="37" alt=""><span>Torrent<span>Watcher</span></span></RouterLink>
      <nav :aria-label="tx('Workspace navigation', 'Навигация')">
        <template v-for="section in sections" :key="section.title">
          <div class="nav-section">{{ section.title }}</div>
          <RouterLink v-for="[key,path] in section.items" :key="key" :to="path" class="nav-item"
                      :class="{active: route.name === key}" :aria-label="t(key)" :title="t(key)">
            <Icon :name="key"/><span>{{ t(key) }}</span>
          </RouterLink>
        </template>
      </nav>
      <div class="rail-footer">
        <div class="rail-status"><span class="rail-status-dot"></span>
          <span><strong>{{ session.current.username }}</strong><small>{{ tx(...(roles[session.current.role] ?? [session.current.role, session.current.role])) }}</small></span></div>
        <button type="button" class="rail-reset" :title="tx('Sign out','Выйти')" @click="logout"><Icon name="logout"/><span>{{ tx('Sign out','Выйти') }}</span></button>
      </div>
    </aside>
    <div class="workspace">
      <header class="topbar">
        <div class="breadcrumb"><span>TorrentWatcher</span><Icon name="caret"/><strong>{{ t(String(route.name ?? 'overview')) }}</strong></div>
        <div class="top-actions">
          <label class="language-picker"><span class="sr-only">{{ tx('Language','Язык') }}</span>
            <select v-model="preferences.locale.value"><option value="ru">RU</option><option value="en">EN</option></select>
          </label>
          <button class="icon-button help-button" type="button" :aria-label="tx('How TorrentWatcher works','Как работает TorrentWatcher')" :title="tx('Help','Справка')" @click="help = true"><Icon name="help"/></button>
        </div>
      </header>
      <main id="main" tabindex="-1"><p v-if="error" class="problem" role="alert">{{ error }}</p><RouterView :key="String(route.name)"/></main>
    </div>
  </template>
  <Modal v-if="help" :title="tx('How TorrentWatcher works','Как работает TorrentWatcher')" @close="help = false">
    <div class="dialog-body help-copy">
      <p>{{ tx('TorrentWatcher matches each torrent to its tracker topic by the URL in the torrent comment and checks the tracker on every assigned qBittorrent client independently.', 'TorrentWatcher находит тему трекера по ссылке в комментарии торрента и проверяет трекер отдельно на каждом назначенном клиенте qBittorrent.') }}</p>
      <p>{{ tx('Only an explicit Not Registered answer from an allowed tracker domain starts a replacement. Timeouts, authentication errors and offline clients only produce warnings.', 'Замену запускает только явный ответ Not Registered от разрешённого домена трекера. Таймауты, ошибки авторизации и недоступный клиент дают только предупреждения.') }}</p>
      <p>{{ tx('A replacement is found through Prowlarr for the exact topic, added stopped with the same path, category and tags, hash-checked and only then started.', 'Замена ищется через Prowlarr по точной теме, добавляется на паузе с тем же путём, категорией и метками, проходит хеш-проверку и только потом запускается.') }}</p>
      <p><strong>{{ tx('Downloaded files are never deleted.', 'Скачанные файлы никогда не удаляются.') }}</strong> {{ tx('The previous torrent is kept stopped or, if you choose, only its entry is removed.', 'Старая раздача остаётся на паузе или, если выбрано, удаляется только её запись.') }}</p>
    </div>
  </Modal>
  <div v-if="toast" class="toast visible" role="status"><Icon name="circleCheck"/><span>{{ toast }}</span></div>
</template>
