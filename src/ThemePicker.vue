<script setup lang="ts">
import { Card } from "@/components/ui/card";
import { Monitor, Moon, Sun } from "@lucide/vue";
import { theme } from "./theme";
const modes = [
  { id: "system", label: "跟随系统", icon: Monitor },
  { id: "dark", label: "深色", icon: Moon },
  { id: "light", label: "浅色", icon: Sun },
] as const;
</script>
<template>
  <Card
    as="section"
    size="panel"
    class="theme-picker flex items-center justify-between flex-wrap gap-4 mb-4"
  >
    <div>
      <h3 id="theme-label">显示模式</h3>
      <p id="theme-note">立即生效，仅保存在当前浏览器。</p>
    </div>
    <div
      class="modes grid grid-cols-3 gap-3"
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
        <span class="sample h-15.5 relative overflow-hidden" aria-hidden="true">
          <span
            v-if="item.id !== 'dark'"
            class="theme-sample absolute inset-0 bg-background grid gap-1"
            ><span /><span
          /></span>
          <span
            v-if="item.id !== 'light'"
            class="theme-sample night absolute inset-0 bg-background grid gap-1"
            ><span /><span
          /></span>
        </span>
        <span class="caption flex items-center gap-1.5 justify-center text-xs"
          ><component :is="item.icon" aria-hidden="true" />{{
            item.label
          }}</span
        >
      </label>
    </div>
  </Card>
</template>
<style scoped>
.theme-picker {
  padding: clamp(16px, 2.2vw, 32px);
}
h3 {
  font-size: 17px;
}
p {
  margin: 0.3rem 0 0;
  color: var(--muted-foreground);
  font-size: 13px;
}
.modes {
  width: min(100%, 25rem);
}
label {
  position: relative;
  display: grid;
  gap: 8px;
  border-radius: 12px;
  color: var(--muted-foreground);
  padding: 6px 6px 8px;
  white-space: nowrap;
  border: 1px solid var(--border);
}
.sample {
  border-radius: 7px;
}
.theme-sample {
  border-left: 23px solid var(--sidebar);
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
  border: 1px solid var(--border);
  border-radius: 4px;
  padding: 4px;
}
.theme-sample span::before,
.theme-sample span::after {
  content: "";
  display: block;
  height: 3px;
  border-radius: 2px;
  background: var(--accent-foreground);
  width: 42%;
}
.theme-sample span::after {
  width: 76%;
  background: var(--border);
  margin-top: 3px;
}
.theme-sample span + span::before {
  background: var(--success);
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
  outline: 2px solid var(--accent-foreground);
  outline-offset: 3px;
}
label:hover {
  color: var(--accent-foreground);
  border-color: var(--ring);
}
.chosen {
  color: var(--accent-foreground);
  background: var(--accent);
  font-weight: 600;
  border-color: var(--accent-foreground);
  box-shadow: inset 0 0 0 1px var(--accent-foreground);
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
