<script setup lang="ts">
import {ref, watch} from 'vue';
import Icon from './Icon.vue';

/* Favicon cached by our API; falls back to the generic icon until one has been downloaded. */
const props = defineProps<{tracker: string; fallback: string}>();
const failed = ref(false);
watch(() => props.tracker, () => { failed.value = false; });
</script>

<template>
  <img v-if="!failed" class="tracker-favicon" :src="`/api/v1/trackers/${encodeURIComponent(tracker)}/icon`" alt="" @error="failed = true">
  <Icon v-else :name="fallback"/>
</template>
