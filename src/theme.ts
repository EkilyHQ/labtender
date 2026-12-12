import { computed, ref } from "vue";

export type Theme = "system" | "dark" | "light";

function storedTheme(): Theme {
  try {
    const saved = localStorage.getItem("theme");
    if (saved === "light" || saved === "dark") return saved;
  } catch {
    // Storage may be blocked. The setting still works for the current page.
  }
  return "system";
}

const system = window.matchMedia("(prefers-color-scheme: dark)");
const systemDark = ref(system.matches);
const preference = ref<Theme>(storedTheme());

export const dark = computed(() =>
  preference.value === "system"
    ? systemDark.value
    : preference.value === "dark",
);

export const theme = computed({
  get: () => preference.value,
  set(value: Theme) {
    preference.value = value;
    try {
      localStorage.setItem("theme", value);
    } catch {
      // Keep the in-memory preference.
    }
  },
});

system.addEventListener("change", (event) => {
  systemDark.value = event.matches;
});
window.addEventListener("storage", (event) => {
  if (event.key === "theme" || event.key === null)
    preference.value = storedTheme();
});
