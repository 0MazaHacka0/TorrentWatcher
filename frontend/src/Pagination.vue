<script setup lang="ts">
import {tx} from './state';
defineProps<{page: number; count: number; previous: string | null; next: string | null; shown?: number}>();
const emit = defineEmits<{change: [page: number]}>();
</script>
<template>
  <footer class="table-footer">
    <span v-if="shown !== undefined">{{ tx('Showing','Показано') }} {{ shown }} {{ tx('of','из') }} {{ count }}</span>
    <span v-else>{{ tx('Total', 'Всего') }} {{ count }}</span>
    <div v-if="previous || next" class="heading-actions">
      <button class="button secondary" :disabled="!previous" @click="emit('change', page - 1)">{{ tx('Previous', 'Назад') }}</button>
      <span>{{ page }}</span>
      <button class="button secondary" :disabled="!next" @click="emit('change', page + 1)">{{ tx('Next', 'Далее') }}</button>
    </div>
  </footer>
</template>
