<script setup lang="ts">
import { Button, buttonVariants } from "@/components/ui/button";
import { nextTick, ref, watch } from "vue";
import { ArrowLeft, X } from "@lucide/vue";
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
    class="option-sheet ml-auto mr-0 my-0 h-dvh max-h-none max-w-none flex-col overflow-hidden border-0 bg-card p-0 text-foreground open:flex compact:w-full"
    ref="panel"
    :class="wide ? 'wide w-[min(1080px,95vw)]' : 'w-[min(755px,98vw)]'"
    :aria-label="title"
    @cancel.prevent="escape"
    @click.self="dismiss"
  >
    <div
      class="bar flex min-h-16 items-center gap-3 border-b border-border bg-muted px-5 py-3 compact:min-h-14 compact:gap-2 compact:px-3.5 compact:py-2.5"
    >
      <Button
        variant="ghost"
        size="icon"
        type="button"
        v-if="back"
        @click="emit('back')"
        :disabled="busy"
        :aria-label="back"
        class="icon border border-border bg-card"
        :title="back"
      >
        <ArrowLeft />
      </Button>
      <h2
        class="m-0 min-w-0 flex-1 truncate text-[17px] tracking-normal compact:text-base"
      >
        {{ title }}
      </h2>
      <slot name="actions" />
      <button
        type="button"
        :class="[
          buttonVariants({ variant: 'ghost', size: 'icon' }),
          'icon border border-border bg-card',
        ]"
        aria-label="关闭"
        autofocus
        ref="close"
        :disabled="busy"
        @click="dismiss"
      >
        <X />
      </button>
    </div>
    <div
      class="sheet-content min-h-0 flex-1 overflow-auto overscroll-contain pb-[env(safe-area-inset-bottom)]"
      ref="body"
    >
      <slot />
    </div>
  </dialog>
</template>
<style scoped>
.option-sheet {
  box-shadow: -10px 0 48px #0e1f3e18;
}
.option-sheet::backdrop {
  background: rgb(14 27 51/0.32);
  backdrop-filter: blur(2px);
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
