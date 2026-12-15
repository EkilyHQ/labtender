<script setup lang="ts">
import { nextTick, ref, watch } from "vue";
import { ArrowLeft, X } from "lucide-vue-next";
const props = defineProps<{
  open: boolean;
  title: string;
  wide?: boolean;
  back?: string;
  busy?: boolean;
}>();
const emit = defineEmits<{ close: []; back: [] }>();
const panel = ref<HTMLDialogElement>();
const body = ref<HTMLElement>();
const close = ref<HTMLButtonElement>();
function dismiss() {
  if (!props.busy) emit("close");
}
function escape() {
  if (props.busy) return;
  if (props.back) emit("back");
  else dismiss();
}
watch(
  () => props.open,
  async (value) => {
    await nextTick();
    if (!panel.value || props.open !== value) return;
    if (value && !panel.value.open) {
      panel.value.showModal();
      body.value?.scrollTo(0, 0);
    } else if (!value && panel.value.open) panel.value.close();
  },
  { immediate: true },
);
watch(
  () => props.back,
  async () => {
    await nextTick();
    body.value?.scrollTo(0, 0);
    if (panel.value?.open) close.value?.focus({ preventScroll: true });
  },
);
</script>
<template>
  <dialog
    class="option-sheet"
    ref="panel"
    :class="{ wide }"
    :aria-label="title"
    @cancel.prevent="escape"
    @click.self="dismiss"
  >
    <div class="bar">
      <button
        type="button"
        v-if="back"
        @click="emit('back')"
        :disabled="busy"
        :aria-label="back"
        class="icon"
        :title="back"
      >
        <ArrowLeft />
      </button>
      <h2>{{ title }}</h2>
      <slot name="actions" />
      <button
        type="button"
        class="icon"
        aria-label="关闭"
        autofocus
        ref="close"
        :disabled="busy"
        @click="dismiss"
      >
        <X />
      </button>
    </div>
    <div class="sheet-content" ref="body"><slot /></div>
  </dialog>
</template>
<style scoped>
.option-sheet {
  width: min(755px, 98vw);
  max-width: none;
  height: 100dvh;
  max-height: none;
  margin: 0 0 0 auto;
  padding: 0;
  border: 0;
  background: var(--card);
  color: var(--ink);
  box-shadow: -10px 0 48px #0e1f3e18;
  overflow: hidden;
}
.option-sheet[open] {
  display: flex;
  flex-direction: column;
}
.option-sheet.wide {
  width: min(1080px, 95vw);
}
.option-sheet::backdrop {
  background: rgb(14 27 51/0.32);
  backdrop-filter: blur(2px);
}
.sheet-content {
  flex: 1;
  min-height: 0;
  overflow: auto;
  overscroll-behavior: contain;
  padding-bottom: env(safe-area-inset-bottom);
}
.bar {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 13px 22px;
  min-height: 64px;
  border-bottom: 1px solid var(--line);
  background: var(--panel);
}
.bar h2 {
  font-size: 17px;
  margin: 0;
  flex: 1;
  min-width: 0;
  letter-spacing: 0;
  white-space: nowrap;
  text-overflow: ellipsis;
  overflow: hidden;
}
.bar .icon {
  color: var(--sub);
  border: 1px solid var(--line);
  background: var(--card);
  border-radius: 50%;
  flex: none;
}
.bar .icon:hover {
  color: var(--accent);
  background: var(--accent-soft);
}
button:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}
@media (max-width: 740px) {
  .option-sheet,
  .option-sheet.wide {
    width: 100%;
  }
  .bar {
    min-height: 56px;
    padding: 10px 14px;
    gap: 9px;
  }
  .bar h2 {
    font-size: 16px;
  }
}
@media (prefers-reduced-motion: no-preference) {
  .option-sheet[open] {
    animation: slide-in 0.21s cubic-bezier(0.2, 0.74, 0.25, 1);
  }
  @keyframes slide-in {
    from {
      opacity: 0;
      transform: translateX(30px);
    }
  }
}
</style>
