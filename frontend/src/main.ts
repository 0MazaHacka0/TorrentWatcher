import { createApp } from 'vue';
import { createPinia } from 'pinia';
import { createRouter, createWebHashHistory } from 'vue-router';
import PrimeVue from 'primevue/config';

import App from './App.vue';
import Dashboard from './Dashboard.vue';
import Torrents from './Torrents.vue';
import Clients from './Clients.vue';
import Integrations from './Integrations.vue';
import Trackers from './Trackers.vue';
import Activity from './Activity.vue';
import Updates from './Updates.vue';
import {i18n} from './state';
import './style.css';
import './production.css';

const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    {path: '/', name: 'overview', component: Dashboard},
    {path: '/torrents', name: 'torrents', component: Torrents},
    {path: '/clients', name: 'clients', component: Clients},
    {path: '/trackers', name: 'trackers', component: Trackers},
    {path: '/indexers', name: 'indexers', component: Integrations, props: { page: 'indexers' }},
    {path: '/notifications', name: 'notifications', component: Integrations, props: { page: 'notifications' }},
    {path: '/settings', name: 'settings', component: Integrations, props: { page: 'settings' }},
    {path: '/updates', name: 'updates', component: Updates},
    {path: '/activity', name: 'activity', component: Activity},
    {path: '/:pathMatch(.*)*', redirect: '/'},
  ],
});
createApp(App).use(createPinia()).use(i18n).use(router).use(PrimeVue, {unstyled: true}).mount('#app');
