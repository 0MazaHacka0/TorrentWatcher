<script setup lang="ts">
import {onMounted, ref} from 'vue';
import {api} from './api';
import type {Client, Page} from './api';
import {announce, problem, time, tx} from './state';
import Badge from './Badge.vue';
import Icon from './Icon.vue';
import Modal from './Modal.vue';

const records = ref<Client[]>([]);
const error = ref('');
const editor = ref(false);
const busy = ref(false);
const draft = ref(empty());
function empty() {
  return {id:'',name:'',base_url:'',username:'',password:'',clear_secret:false,tls_verify:true,enabled:true,timeout:15,storage_group:'',has_password:false};
}
async function load() {
  try {
    const list = await api<Page<Client>>('clients?page_size=200');
    records.value = list.results;
  } catch (e) { error.value = problem(e); }
}
onMounted(load);
function edit(row?: Client) {
  draft.value = row ? { ...empty(), ...row } : empty();
  error.value = '';
  editor.value = true;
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
    const {id, name, base_url, username, password, clear_secret, tls_verify, enabled, timeout, storage_group} = draft.value;
    await api(id ? 'clients/' + id : 'clients', id ? 'PATCH' : 'POST',
      {name, base_url, username, password, clear_secret, tls_verify, enabled, timeout, storage_group});
    editor.value = false;
    announce(tx('Client saved.', 'Клиент сохранён.'));
  });
}
function test(row: Client) {
  void change(async () => {
    const result = await api<{version: string; api_version: string; torrents: number}>('clients/' + row.id + '/test','POST');
    announce('qBittorrent ' + result.version + ' · API ' + result.api_version + ' · ' + result.torrents + ' ' + tx('torrents','раздач'));
  });
}
function remove(row: Client) {
  void change(async () => {
    if (!window.confirm(tx('Remove the saved client configuration?', 'Удалить сохранённое подключение?'))) return;
    await api('clients/' + row.id, 'DELETE');
    announce(tx('Client configuration removed.', 'Подключение удалено.'));
  });
}
</script>
<template>
  <div class="page-heading">
    <div><h1>{{ tx('Download clients','Клиенты загрузки') }}</h1><p>{{ tx('Configure independent qBittorrent Web UI connections.','Настройте подключения к отдельным экземплярам qBittorrent.') }}</p></div>
    <button class="button primary" @click="edit()"><Icon name="plus"/>{{ tx('Add client','Добавить клиента') }}</button>
  </div>
  <p v-if="error && !editor" class="problem" role="alert">{{ error }}</p>
  <div class="client-grid">
    <section v-for="row in records" :key="row.id" class="panel config-card">
      <div class="config-header"><span class="glyph metric-icon blue"><Icon name="clients"/></span><Badge :state="row.enabled ? row.health : 'disabled'"/></div>
      <h2>{{ row.name }}</h2><p class="endpoint">{{ row.base_url }}</p>
      <div class="config-meta"><span>qBittorrent {{ row.version || '—' }}<template v-if="row.api_version"> · API {{ row.api_version }}</template></span><span>{{ time(row.last_seen) }}</span></div>
      <div class="config-actions">
        <button class="button" :disabled="busy" @click="edit(row)"><Icon name="edit"/>{{ tx('Edit','Изменить') }}</button>
        <button class="button secondary" :disabled="busy" @click="test(row)"><Icon name="activity"/>{{ tx('Test connection','Проверить подключение') }}</button>
        <button class="icon-button danger" :disabled="busy" :title="tx('Delete','Удалить')" :aria-label="tx('Delete','Удалить') + ' ' + row.name" @click="remove(row)"><Icon name="trash"/></button>
      </div>
    </section>
  </div>
  <p v-if="!records.length && !error" class="panel empty-block">{{ tx('Add the first qBittorrent instance.', 'Добавьте первый экземпляр qBittorrent.') }}</p>
  <Modal v-if="editor" :title="draft.id ? tx('Edit client','Изменить клиента') : tx('Add client','Добавить клиента')" @close="editor = false">
    <form class="dialog-body" @submit.prevent="save">
      <label class="field"><span>{{ tx('Display name','Название') }}</span><input v-model="draft.name" required maxlength="100" autofocus></label>
      <label class="field"><span>{{ tx('Web UI URL','Адрес Web UI') }}</span><input v-model="draft.base_url" type="url" required placeholder="http://qbittorrent:8080"></label>
      <div class="form-grid">
        <label class="field"><span>{{ tx('Username','Имя пользователя') }}</span><input v-model="draft.username" autocomplete="off"></label>
        <label class="field"><span>{{ tx('Password','Пароль') }}</span><input v-model="draft.password" type="password" autocomplete="new-password" :placeholder="draft.has_password ? tx('Already saved','Уже сохранён') : ''"></label>
      </div>
      <div class="form-grid">
        <label class="field"><span>{{ tx('Timeout, seconds','Таймаут, секунды') }}</span><input v-model.number="draft.timeout" type="number" min="2" max="60" required></label>
        <label class="field"><span>{{ tx('Storage group','Группа хранилища') }}</span><input v-model="draft.storage_group" placeholder="nas-media"></label>
      </div>
      <label class="toggle-row"><span><strong>{{ tx('Enable client','Включить клиента') }}</strong><small>{{ tx('Disabled clients are never contacted.', 'К отключённому клиенту запросы не отправляются.') }}</small></span><input v-model="draft.enabled" class="switch" type="checkbox"></label>
      <label class="toggle-row"><span><strong>{{ tx('Verify TLS certificate','Проверять TLS-сертификат') }}</strong><small>{{ tx('Applies only to this connection.', 'Действует только для этого подключения.') }}</small></span><input v-model="draft.tls_verify" class="switch" type="checkbox"></label>
      <label v-if="draft.has_password" class="toggle-row"><span><strong>{{ tx('Clear saved password','Сбросить сохранённый пароль') }}</strong></span><input v-model="draft.clear_secret" class="switch" type="checkbox"></label>
      <p v-if="error" class="problem" role="alert">{{ error }}</p>
      <div class="form-actions"><button class="button secondary" type="button" @click="editor = false">{{ tx('Cancel','Отмена') }}</button><button class="button primary" :disabled="busy">{{ tx('Save client','Сохранить клиента') }}</button></div>
    </form>
  </Modal>
</template>
