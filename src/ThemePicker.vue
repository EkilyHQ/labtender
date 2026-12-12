<script setup lang="ts">
import { Monitor, Moon, Sun } from "lucide-vue-next";
import { theme } from "./theme";
const modes = [
  { id: "system", label: "跟随系统", icon: Monitor },
  { id: "dark", label: "深色", icon: Moon },
  { id: "light", label: "浅色", icon: Sun },
] as const;
</script>
<template>
  <section class="theme-picker">
    <div>
      <h3 id="theme-label">显示模式</h3>
      <p id="theme-note">立即生效，仅保存在当前浏览器。</p>
    </div>
    <div
      class="modes"
      role="radiogroup"
      aria-labelledby="theme-label"
      aria-describedby="theme-note"
    >
      <label
        v-for="item in modes"
        :key="item.id"
        :class="{ chosen: theme === item.id }"
      >
        <input v-model="theme" type="radio" name="theme" :value="item.id" />
        <component :is="item.icon" aria-hidden="true" />
        {{ item.label }}
      </label>
    </div>
  </section>
</template>
<style scoped>
.theme-picker {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 1rem;
  padding: clamp(16px, 2.2vw, 32px);
  margin-bottom: 1rem;
}
h3 {
  font-size: 17px;
}
p {
  margin: 0.3rem 0 0;
  color: var(--sub);
  font-size: 13px;
}
.modes {
  display: grid;
  grid-template-columns: 1.4fr 1fr 1fr;
  width: min(100%, 21rem);
  padding: 4px;
  border-radius: 11px;
  background: var(--bg);
}
label {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 2.35rem;
  gap: 0.38rem;
  border-radius: 8px;
  color: var(--sub);
  white-space: nowrap;
}
input {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  cursor: pointer;
  opacity: 0;
  margin: 0;
}
label:has(:focus-visible) {
  outline: 2px solid var(--green);
  outline-offset: 1px;
}
label:hover {
  color: var(--green);
}
.chosen {
  color: var(--green);
  background: var(--card);
  font-weight: 600;
  box-shadow:
    0 1px 3px #081b1730,
    0 0 0 1px var(--line);
}
svg {
  width: 1rem;
  height: 1rem;
}
@media (max-width: 720px) {
  .modes {
    width: 100%;
  }
  label {
    font-size: 13px;
    gap: 0.22rem;
    min-height: 2.6rem;
  }
}
@media (prefers-reduced-motion: no-preference) {
  label {
    transition:
      color 0.16s,
      background-color 0.16s,
      box-shadow 0.16s;
  }
}
</style>
