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
        <span class="sample" aria-hidden="true">
          <span v-if="item.id !== 'dark'" class="theme-sample"
            ><span /><span
          /></span>
          <span v-if="item.id !== 'light'" class="theme-sample night"
            ><span /><span
          /></span>
        </span>
        <span class="caption"
          ><component :is="item.icon" aria-hidden="true" />{{
            item.label
          }}</span
        >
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
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
  width: min(100%, 25rem);
}
label {
  position: relative;
  display: grid;
  gap: 8px;
  border-radius: 12px;
  color: var(--sub);
  padding: 6px 6px 8px;
  white-space: nowrap;
  border: 1px solid var(--line);
}
.sample {
  height: 62px;
  position: relative;
  overflow: hidden;
  border-radius: 7px;
}
.theme-sample {
  position: absolute;
  inset: 0;
  background: var(--bg);
  border-left: 23px solid var(--rail-bg);
  display: grid;
  gap: 4px;
  padding: 7px;
}
.theme-sample + .night {
  clip-path: polygon(60% 0, 100% 0, 100% 100%, 40% 100%);
}
.theme-sample::before {
  content: "";
  position: absolute;
  width: 15px;
  height: 5px;
  top: 9px;
  left: -19px;
  border-radius: 2px;
  background: #568aff;
  box-shadow:
    0 10px #ffffff40,
    0 20px #ffffff40;
}
.theme-sample span {
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: 4px;
  padding: 4px;
}
.theme-sample span::before,
.theme-sample span::after {
  content: "";
  display: block;
  height: 3px;
  border-radius: 2px;
  background: var(--accent);
  width: 42%;
}
.theme-sample span::after {
  width: 76%;
  background: var(--line);
  margin-top: 3px;
}
.theme-sample span + span::before {
  background: var(--positive);
}
.caption {
  display: flex;
  align-items: center;
  gap: 6px;
  justify-content: center;
  font-size: 13px;
}
input {
  position: absolute;
  inset: 0;
  z-index: 1;
  width: 100%;
  height: 100%;
  cursor: pointer;
  opacity: 0;
  margin: 0;
}
label:has(:focus-visible) {
  outline: 2px solid var(--accent);
  outline-offset: 3px;
}
label:hover {
  color: var(--accent);
  border-color: var(--field-focus);
}
.chosen {
  color: var(--accent);
  background: var(--accent-soft);
  font-weight: 600;
  border-color: var(--accent);
  box-shadow: inset 0 0 0 1px var(--accent);
}
svg {
  width: 1rem;
  height: 1rem;
}
@media (max-width: 780px) {
  .modes {
    width: 100%;
    gap: 8px;
  }
}
@media (max-width: 400px) {
  .modes {
    gap: 6px;
  }
  .caption {
    font-size: 12px;
  }
  .caption svg {
    display: none;
  }
  .theme-sample {
    border-left-width: 16px;
    padding: 6px;
  }
  .theme-sample::before {
    left: -13px;
    width: 10px;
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
