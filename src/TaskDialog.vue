<script setup lang="ts">
import { Button } from "@/components/ui/button";
import {
  onActivated,
  onBeforeUnmount,
  onMounted,
  ref,
  type Component,
} from "vue";
import { FileBox, X } from "@lucide/vue";

defineProps<{
  kind: string;
  title: string;
  device: string;
  state: string;
  tone: string;
  icon?: Component;
  facts: [string, string][];
}>();
const emit = defineEmits<{ close: [] }>();
const modal = ref<HTMLDialogElement>();
function open() {
  if (modal.value && !modal.value.open) modal.value.showModal();
}
function dismiss() {
  modal.value?.close();
  emit("close");
}
onMounted(open);
onActivated(open);
onBeforeUnmount(() => modal.value?.close());
</script>
<template>
  <dialog
    ref="modal"
    class="task-dialog"
    :class="{ split: !!$slots.preview }"
    :aria-label="kind + '详情 · ' + title"
    :data-tone="tone"
    @cancel.prevent="dismiss"
    @click.self="dismiss"
  >
    <div class="sheet @container flex flex-col wrap-anywhere">
      <div class="heading gap-3 border-b border-b-hairline">
        <span class="symbol w-10.5 h-10.5" aria-hidden="true"
          ><component :is="icon || FileBox"
        /></span>
        <div class="heading-text flex-1 min-w-0 overflow-auto">
          <h2>{{ title }}</h2>
          <div
            class="subtitle gap-x-2.5 gap-y-1 text-muted-foreground text-xs flex-wrap"
          >
            <span>{{ device }}</span>
            <span class="state text-2xs font-semibold whitespace-nowrap">{{
              state
            }}</span>
          </div>
        </div>
        <Button
          variant="ghost"
          size="icon"
          class="close"
          type="button"
          aria-label="关闭"
          autofocus
          @click="dismiss"
        >
          <X />
        </Button>
      </div>
      <div class="body overflow-y-auto overscroll-contain">
        <div class="details">
          <dl class="facts">
            <div v-for="[label, value] of facts" :key="label">
              <dt>{{ label }}</dt>
              <dd>{{ value }}</dd>
            </div>
          </dl>
          <slot />
        </div>
        <slot name="preview" />
      </div>
    </div>
  </dialog>
</template>
<style scoped>
.task-dialog {
  --inset: clamp(16px, 3.5vw, 24px);
  width: min(660px, calc(100vw - 28px));
  max-width: none;
  max-height: none;
  overflow: hidden;
  border: none;
  padding: 0;
  border-radius: 22px;
  color: var(--foreground);
  background: var(--card);
  font-size: 14px;
  box-shadow:
    0 18px 70px #050f2840,
    0 0 0 1px var(--border);
}
.task-dialog:not(:has(.job)) {
  width: min(510px, calc(100vw - 28px));
}
.task-dialog[data-tone="queue"] {
  --tone: var(--queue-ink);
  --tint: var(--queue-soft);
}
.task-dialog::backdrop {
  background: #09142a66;
  backdrop-filter: blur(4px);
}
.sheet {
  max-height: calc(100dvh - 32px);
}
.heading,
.subtitle,
.symbol,
.close {
  display: flex;
  align-items: center;
}
.heading {
  padding: 19px var(--inset) 16px;
}
.symbol,
.close {
  flex: none;
  justify-content: center;
}
.symbol {
  border-radius: 13px;
  color: var(--tone);
  background: var(--tint);
}
.symbol svg {
  width: 22px;
  height: 22px;
}
.heading-text {
  max-height: 28dvh;
}
h2 {
  margin: 0;
  font-size: 18px;
  font-weight: 650;
  line-height: 1.35;
  letter-spacing: -0.015em;
}
.subtitle {
  margin-top: 5px;
}
.state {
  color: var(--tone);
  background: var(--tint);
  border-radius: 16px;
  padding: 2px 9px;
}
.close {
  width: 34px;
  height: 34px;
  border-radius: 50%;
  background: var(--background);
  color: var(--muted-foreground);
}
.close:hover {
  background: var(--border);
  color: var(--foreground);
}
.body {
  padding: 0 var(--inset) 19px;
}
.facts {
  margin: 0;
  padding-top: 16px;
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 8rem), 1fr));
  gap: 12px 16px;
  font-size: 13px;
}
dt {
  color: var(--muted-foreground);
  margin-bottom: 4px;
}
dd {
  margin: 0;
  font-weight: 580;
  font-variant-numeric: tabular-nums;
}
@container (max-width: 510px) {
  .heading {
    gap: 9px;
    padding-block: 15px;
  }
  h2 {
    font-size: 16px;
  }
  .symbol {
    width: 35px;
    height: 35px;
    border-radius: 10px;
  }
  .symbol svg {
    width: 19px;
    height: 19px;
  }
  .subtitle {
    font-size: 12px;
    gap: 4px 7px;
  }
  .facts {
    grid-template-columns: minmax(0, 1fr);
    gap: 10px;
  }
  .facts > div {
    display: flex;
    justify-content: space-between;
    gap: 12px;
  }
  dt {
    flex: none;
    margin: 0;
  }
  dd {
    text-align: right;
  }
}
@container (max-width: 334px) {
  .symbol {
    display: none;
  }
}

.split:has(.job.large) .details {
  display: none;
}
@media (min-width: 960px) {
  .split:not(:has(.job.large)) {
    width: min(1240px, 94vw);
  }
  .split:not(:has(.job.large)) .body {
    display: grid;
    grid-template-columns: minmax(0, 1fr) clamp(320px, 31vw, 390px);
    align-items: start;
    gap: var(--inset);
    padding-block: 0;
  }
  .split .details {
    grid-area: 1 / 2;
    padding: 8px 0 24px var(--inset);
    border-left: 1px solid var(--hairline);
    align-self: stretch;
    container-type: inline-size;
    min-width: 0;
  }
  .split .facts {
    grid-template-columns: 1fr;
    gap: 16px;
  }
  .split .facts > div {
    display: flex;
    justify-content: space-between;
    gap: 12px;
  }
  .split dt {
    margin: 0;
    flex: none;
  }
  .split dd {
    text-align: right;
  }
}
.task-dialog:has(.job.large) {
  margin: 0;
  width: 100vw;
  height: 100dvh;
  border-radius: 0;
}
.sheet:has(.job.large) {
  max-height: none;
  height: 100%;
}
.sheet:has(.job.large) .heading {
  display: none;
}
@media (prefers-reduced-motion: no-preference) {
  .task-dialog[open] {
    animation: appear 160ms ease-out;
  }
  @keyframes appear {
    from {
      opacity: 0;
    }
  }
}
@media (prefers-contrast: more) {
  .task-dialog {
    outline: 1px solid var(--foreground);
  }
}
</style>
