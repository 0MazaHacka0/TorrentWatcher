<script setup lang="ts">
import {computed} from 'vue';

const props = defineProps<{name: string}>();

/* Static line drawings from the interface prototype (24×24, stroke-based); rendered with v-html. */
const drawings: Record<string, string> = {
  overview: '<rect x="3" y="3" width="7" height="7" rx="1.3"/><rect x="14" y="3" width="7" height="7" rx="1.3"/><rect x="3" y="14" width="7" height="7" rx="1.3"/><rect x="14" y="14" width="7" height="7" rx="1.3"/>',
  torrents: '<path d="m12 3 9 5-9 5-9-5 9-5ZM3 12l9 5 9-5M3 16l9 5 9-5"/>',
  clients: '<rect x="3" y="4" width="18" height="7" rx="2"/><rect x="3" y="13" width="18" height="7" rx="2"/><path d="M7 7.5h.01M7 16.5h.01M16 7.5h1M16 16.5h1"/>',
  trackers: '<circle cx="12" cy="12" r="8.5"/><path d="M3.5 12h17M12 3.5c2.3 2.4 3.5 5.2 3.5 8.5s-1.2 6.1-3.5 8.5c-2.3-2.4-3.5-5.2-3.5-8.5s1.2-6.1 3.5-8.5Z"/>',
  indexers: '<circle cx="12" cy="12" r="8.5"/><path d="M12 8a4 4 0 1 0 4 4m-4 0 7.5-7.5"/><circle cx="12" cy="12" r="1"/>',
  activity: '<path d="M3 12h5l3-7 4 14 3-7h3"/>',
  settings: '<path d="M4 7h16M4 17h16"/><circle cx="8" cy="7" r="2.4" fill="var(--icon-bg, var(--panel))"/><circle cx="16" cy="17" r="2.4" fill="var(--icon-bg, var(--panel))"/>',
  updates: '<path d="M20 7v5h-5M4 17v-5h5"/><path d="M5.4 8a7.5 7.5 0 0 1 12.4-2l2.2 2M4 16l2.2 2a7.5 7.5 0 0 0 12.4-2"/>',
  notifications: '<path d="M3 11.5 20 4l-3.5 16-5.2-4.6L8 18v-4.8l8.2-7.4-10 5.8-3.2-.1Z"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  alert: '<path d="M10.3 4.9 3 17.6A1.6 1.6 0 0 0 4.4 20h15.2a1.6 1.6 0 0 0 1.4-2.4L13.7 4.9a2 2 0 0 0-3.4 0Z"/><path d="M12 9v3.5m0 3.5h.01"/>',
  circleCheck: '<circle cx="12" cy="12" r="8.5"/><path d="m8.5 12 2.3 2.3 4.7-4.8"/>',
  search: '<circle cx="10.5" cy="10.5" r="5.5"/><path d="m15 15 4.5 4.5"/>',
  caret: '<path d="m9 6 6 6-6 6"/>',
  play: '<path d="m8 5 11 7-11 7V5Z"/>',
  check: '<path d="m5 12 4 4L19 6"/>',
  close: '<path d="m6 6 12 12M18 6 6 18"/>',
  help: '<circle cx="12" cy="12" r="9"/><path d="M9.5 9.1a2.5 2.5 0 1 1 3.1 2.4c-.6.2-.7.8-.7 1.4m.1 3.2h.01"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  box: '<path d="m12 3 8 4.5v9L12 21l-8-4.5v-9L12 3Zm-8 4.5 8 4.5 8-4.5M12 12v9M8 5.25l8 4.5"/>',
  link: '<path d="M10 14a4 4 0 0 0 5.7.2l3-3a4 4 0 1 0-5.7-5.7l-1.5 1.5m2.5 3a4 4 0 0 0-5.7-.2l-3 3a4 4 0 0 0 5.7 5.7l1.5-1.5"/>',
  edit: '<path d="m13.5 6.5 4 4M5 19l4.4-1L19 8.4A2.8 2.8 0 0 0 15.1 4.5L5.7 14l-.7 5Z"/>',
  shield: '<path d="M12 3 4.5 6v5c0 4.5 3 7.9 7.5 10 4.5-2.1 7.5-5.5 7.5-10V6L12 3Z"/><path d="m9 12 2 2 4-4"/>',
  dots: '<circle cx="5" cy="12" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/>',
  logout: '<path d="M11 4H5v16h6m3-13 5 5-5 5m-5-5h10"/>',
  download: '<path d="M12 4v11m-4.5-4.5L12 15l4.5-4.5M5 20h14"/>',
  trash: '<path d="M4 7h16M9 7V4.5h6V7m-8.5 0 .8 12.5h9.4L17.5 7M10 11v5m4-5v5"/>',
  palette: '<path d="M12 3.5a8.5 8.5 0 0 0 0 17c1.2 0 1.8-.8 1.8-1.7 0-1.3-1-1.6-1-2.7 0-.9.7-1.6 1.6-1.6h2.1a4 4 0 0 0 4-4C20.5 6.6 16.7 3.5 12 3.5Z"/><circle cx="7.8" cy="11" r="1"/><circle cx="10.5" cy="7.5" r="1"/><circle cx="15" cy="7.8" r="1"/>',
};
const markup = computed(() => drawings[props.name] ?? drawings.help);
</script>

<template>
  <svg class="icon" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor"
       stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" v-html="markup"></svg>
</template>
