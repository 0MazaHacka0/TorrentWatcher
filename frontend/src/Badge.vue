<script setup lang="ts">
import {computed} from 'vue';
import {label} from './state';
const props = defineProps<{state: string}>();
const tones: Record<string,string> = {
  working:'teal', online:'teal', success:'teal', succeeded:'teal', not_registered:'red', failed:'red',
  error:'red', unreachable:'amber', warning:'amber', awaiting_approval:'amber', uncertain:'red',
  mixed:'amber', cleanup_pending:'amber', running:'blue', queued:'blue', info:'blue', auth_error:'red',
  seeding:'teal', downloading:'blue', stalled:'amber', checking:'amber', moving:'blue', queued_torrent:'blue',
  torrent_error:'red', missing_files:'red', tracker_registered:'teal', tracker_absent:'red', tracker_updated:'amber',
};
const tone = computed(() => tones[props.state] ?? 'muted');
</script>

<template><span :class="['badge', tone]"><i></i>{{ label(state) }}</span></template>
