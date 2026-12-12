<script setup lang="ts">
import { ref, nextTick, watch } from "vue";
import { ChevronDown, FileBox } from "lucide-vue-next";
import PrintHistory from "./PrintHistory.vue";
import JobPreview from "./JobPreview.vue";
const props = defineProps<{
  device: string;
  active: boolean;
  base?: string;
  layer: number | null;
}>();
const expanded = ref(false);
watch(
  () => props.base,
  () => (expanded.value = false),
);
const list = ref<HTMLElement>();
async function toggle() {
  expanded.value = !expanded.value;
  if (!expanded.value) return;
  await nextTick();
  const el = list.value?.querySelector("li");
  if (el && el.getBoundingClientRect().bottom > innerHeight) {
    el.scrollIntoView({
      block: "start",
      behavior: matchMedia("(prefers-reduced-motion:reduce)").matches
        ? "instant"
        : "smooth",
    });
  }
}
</script>
<template>
  <section ref="list" class="task-list">
    <h3>打印任务</h3>
    <ul>
      <li v-if="active">
        <component
          :is="base ? 'button' : 'div'"
          class="task-line"
          :aria-expanded="base ? expanded : undefined"
          :aria-controls="base ? 'job-detail' : undefined"
          @click="base && toggle()"
        >
          <FileBox class="file" />
          <slot />
          <ChevronDown v-if="base" class="chevron" />
        </component>
        <div id="job-detail" v-if="base" v-show="expanded">
          <JobPreview v-if="expanded" :base="base" :layer="layer" />
        </div>
      </li>
      <PrintHistory :device="device" :active="active" />
    </ul>
    <slot name="issues" />
  </section>
</template>
<style scoped>
.task-list {
  grid-column: 1/-1;
  scroll-margin-top: 12px;
  padding: 0;
  container-type: inline-size;
}
h3 {
  padding: 16px 21px 12px;
}
ul {
  margin: 0;
  padding: 0;
  list-style: none;
}
li,
#job-detail {
  border-top: 1px solid var(--line);
}
.task-line {
  display: grid;
  grid-template-columns: auto minmax(0, 1.3fr) minmax(170px, 1fr) auto auto;
  gap: 22px;
  align-items: center;
  padding: 15px 21px;
  width: 100%;
  border-radius: 0 0 12px 12px;
}
button.task-line:hover,
button[aria-expanded="true"] {
  background: var(--bg);
}
button[aria-expanded="true"] {
  border-radius: 0;
}
.file {
  color: var(--green);
  width: 21px;
  height: 21px;
}
.chevron {
  color: var(--sub);
}
[aria-expanded="true"] .chevron {
  transform: rotate(180deg);
}
:slotted(.task-name) {
  overflow-wrap: anywhere;
  font-weight: 600;
}
:slotted(.task-time) {
  text-align: right;
  font-size: 13px;
  display: grid;
  gap: 3px;
}
:slotted(.task-time b) {
  font-weight: 500;
  color: var(--green);
}
:slotted(.task-progress) {
  min-width: 0;
}
:slotted(.task-progress .track) {
  margin-top: 6px;
}
:slotted(.error) {
  margin: 8px 20px 16px;
}
@container (max-width:670px) {
  .task-line {
    padding: 13px 15px;
    grid-template-columns: auto 1fr auto;
    gap: 10px;
  }
  h3 {
    padding: 13px 15px;
  }
  .chevron {
    grid-area: 1/3;
  }
  :slotted(.task-progress),
  :slotted(.task-time) {
    grid-column: 1/-1;
  }
  :slotted(.task-time) {
    display: flex;
    justify-content: space-between;
    gap: 6px;
    flex-wrap: wrap;
    text-align: left;
  }
}
@media (prefers-reduced-motion: no-preference) {
  .chevron {
    transition: transform 0.2s ease;
  }
  #job-detail {
    animation: confirm-action 0.2s ease-out;
  }
}
</style>
