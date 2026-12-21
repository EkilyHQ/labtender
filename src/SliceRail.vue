<script setup lang="ts">
import { Pause } from "@lucide/vue";
defineProps<{
  image?: string;
  marks: { layer: number; percent: number }[];
  selected?: number;
  live?: boolean;
  progress?: number | null;
}>();
defineEmits<{ select: [layer: number] }>();
</script>
<template>
  <div class="layer-slider" :class="{ live }">
    <span
      class="color-track"
      :style="{ backgroundImage: image }"
      aria-hidden="true"
    >
      <span
        v-if="live && progress != null"
        class="live-thumb"
        :style="{ left: progress + '%' }"
      />
    </span>
    <div v-if="marks.length" class="pause-rail">
      <component
        v-for="m in marks"
        :key="m.layer"
        :is="live ? 'span' : 'button'"
        :type="live ? undefined : 'button'"
        class="pause-mark"
        :style="{ left: m.percent + '%' }"
        :title="'第 ' + m.layer + ' 层暂停' + (live ? '' : ' · 点击预览')"
        :aria-label="live ? undefined : '预览第 ' + m.layer + ' 层暂停点'"
        :aria-pressed="live ? undefined : selected === m.layer"
        @click="!live && $emit('select', m.layer)"
      >
        <Pause :size="11" fill="currentColor" aria-hidden="true" /><span>{{
          m.layer
        }}</span>
      </component>
    </div>
    <slot />
  </div>
</template>
<style>
.layer-slider.live {
  height: 24px;
  margin-inline: -8px;
}
.layer-slider {
  min-width: 78px;
  flex: 1;
  position: relative;
}
.layer-slider.live:has(.pause-rail) {
  margin-bottom: 32px;
}
.pause-rail {
  position: absolute;
  left: 8px;
  right: 8px;
  top: 100%;
  height: 24px;
}
.layer-slider .pause-mark {
  position: absolute;
  bottom: 0;
  /* Keep centering independent of the shared button press transform. */
  translate: -50% 0;
  height: 21px;
  width: max-content;
  white-space: nowrap;
  display: flex;
  align-items: center;
  gap: 2px;
  padding: 0 5px;
  background: var(--warning-soft);
  color: var(--warning);
  font-size: 11px;
  border-radius: 6px;
  cursor: pointer;
}
.pause-mark::after {
  content: "";
  position: absolute;
  bottom: 100%;
  left: 50%;
  transform: translateX(-50%);
  border: 4px solid transparent;

  border-bottom-color: var(--warning-soft);
}
.layer-slider .pause-mark:is(:hover, :focus-visible, [aria-pressed="true"]) {
  background: #ffbf52;
  color: #472800;
  z-index: 1;
}
.layer-slider
  .pause-mark:is(:hover, :focus-visible, [aria-pressed="true"])::after {
  border-bottom-color: #ffbf52;
}
.layer-slider .pause-mark:is(:hover, :focus-visible) {
  z-index: 2;
}
@container (max-width:435px) {
  .layer-slider.live:has(.pause-rail) {
    margin-bottom: 30px;
  }
  .layer-slider .pause-mark {
    padding: 0 3px;
  }
}
.color-track {
  position: absolute;
  left: 8px;
  right: 8px;
  top: 50%;
  transform: translateY(-50%);
  height: 10px;
  border-radius: 6px;
  background-size: 100% 100%;
  box-shadow:
    0 0 0 1px #8191aa99,
    inset 0 1px 2px #0002;
  pointer-events: none;
}
.layer-slider .live-thumb {
  appearance: none;
  width: 16px;
  height: 20px;
  border: 2px solid white;
  border-radius: 6px;
  box-shadow:
    0 0 0 1px #172a49,
    0 2px 4px #08132c55;
  background: #20365a44;
  position: absolute;
  top: 50%;
  transform: translate(-50%, -50%);
}
.layer-slider input[type="range"]::-webkit-slider-thumb {
  appearance: none;
  width: 16px;
  height: 20px;
  border: 2px solid white;
  border-radius: 6px;
  box-shadow:
    0 0 0 1px #172a49,
    0 2px 4px #08132c55;
  background: #20365a44;
}
.layer-slider input[type="range"]::-moz-range-thumb {
  width: 12px;
  height: 16px;
  border: 2px solid white;
  border-radius: 6px;
  box-shadow:
    0 0 0 1px #172a49,
    0 2px 4px #08132c55;
  background: #20365a44;
}
.layer-slider input[type="range"] {
  appearance: none;
  position: relative;
  background: transparent;
  cursor: pointer;
  height: 24px;
  width: 100%;
  display: block;
  margin: 0;
  accent-color: var(--accent-foreground);
}
</style>
