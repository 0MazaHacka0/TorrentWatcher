<script setup lang="ts">
import {computed} from 'vue';
import Icon from './Icon.vue';
import type {Job} from './api';
import {label, stageDetails, stages, tx} from './state';

const props = defineProps<{job?: Job}>();

type Step = {key: string; state: '' | 'passed' | 'running' | 'failed' | 'skipped'; detail: string};
const failedStates = ['failed', 'uncertain', 'cancelled', 'rejected', 'cleanup_pending'];

/* Derive the visual state of every stage from the persisted job stage and state. */
const steps = computed<Step[]>(() => {
  const job = props.job;
  const reached = job ? stages.indexOf(job.stage as typeof stages[number]) : -1;
  return stages.map((key, index) => {
    const detail = tx(...stageDetails[key]);
    if (!job || reached < 0) return {key, state: '', detail};
    if (index < reached) return {key, state: 'passed', detail};
    if (index > reached) {
      return {key, state: ['succeeded', 'no_change'].includes(job.state) ? 'skipped' : '', detail};
    }
    if (job.state === 'succeeded' || job.state === 'awaiting_approval') return {key, state: 'passed', detail};
    if (job.state === 'no_change') return {key, state: 'skipped', detail: label(job.state)};
    if (failedStates.includes(job.state)) {
      return {key, state: 'failed', detail: [label(job.state), job.error].filter(Boolean).join(' · ')};
    }
    return {key, state: 'running', detail};
  });
});
</script>

<template>
  <ol class="pipeline" :aria-label="tx('Update workflow','Этапы замены')">
    <li v-for="(step, index) in steps" :key="step.key" :class="step.state">
      <span class="step-mark">
        <Icon v-if="step.state === 'passed'" name="check"/>
        <Icon v-else-if="step.state === 'failed'" name="close"/>
        <template v-else-if="step.state === 'skipped'">–</template>
        <template v-else>{{ index + 1 }}</template>
      </span>
      <span><strong>{{ label(step.key) }}</strong><small>{{ step.detail }}</small></span>
    </li>
  </ol>
</template>
