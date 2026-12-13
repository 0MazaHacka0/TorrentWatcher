<script setup lang="ts">
import {onMounted, ref} from 'vue';
import Icon from './Icon.vue';
import {tx} from './state';
defineProps<{title: string; wide?: boolean}>();
const emit = defineEmits<{close: []}>();
const element = ref<HTMLDialogElement>();
onMounted(() => element.value?.showModal());
</script>

<template>
  <dialog ref="element" aria-labelledby="dialog-title" :class="{'dialog-wide': wide}" @close="emit('close')"
          @cancel.prevent="emit('close')">
    <div class="dialog-head"><h2 id="dialog-title">{{ title }}</h2>
      <button class="icon-button" type="button" :aria-label="tx('Close', 'Закрыть')" @click="emit('close')">
        <Icon name="close"/>
      </button>
    </div>
    <slot/>
  </dialog>
</template>
