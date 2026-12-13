<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from "vue";
import { Bot, Download, ShieldCheck } from "lucide-vue-next";
import SetupCommand from "./SetupCommand.vue";

const props = defineProps<{ embedded?: boolean; demo: boolean }>();
const clients = ["Codex 插件", "Codex CLI", "Claude Code"];
const modes = [
  {
    id: "read",
    label: "只读",
    note: "可查询设备、耗材和任务，按需查看相机画面。",
  },
  {
    id: "queue",
    label: "可排队",
    note: "可预检照片和切片，将 3D 任务加入队尾。不会开印。",
  },
  {
    id: "print",
    label: "可开印",
    note: "在排队基础上允许打印。每次开印都要在客户端确认，未确认不会发送。",
  },
];
const client = ref(clients[0]);
const mode = ref(modes[0].id);
const plugin = computed(() => client.value === "Codex 插件");
const fallback = "http://127.0.0.1:8080";
const origin = location.origin;
const current =
  /^http:\/\/(?:localhost|[a-z0-9][a-z0-9-]{0,62}\.local|(?:127|10|192\.168|172\.(?:1[6-9]|2\d|3[01])|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7]))\.[\d.]+)(?::\d{1,5})?$/i;
const base = ref(props.embedded && current.test(origin) ? origin : fallback);
const controller = new AbortController();
const loading = ref(true);
const binary = '"$HOME/.local/share/labtender-mcp/bin/labtender-mcp"';
const install = [
  'python3 -m venv "$HOME/.local/share/labtender-mcp"',
  '"$HOME/.local/share/labtender-mcp/bin/python" -m pip install --upgrade "$HOME/Downloads/labtender-mcp.zip"',
].join(" &&\n");
const register = computed(() => {
  const codex = client.value === "Codex CLI";
  if (mode.value === "read") {
    const command = codex
      ? "codex mcp add labtender --url"
      : "claude mcp add --scope user --transport http labtender";
    return `${command} ${base.value}/mcp`;
  }
  const command = codex
    ? "codex mcp add labtender --"
    : "claude mcp add --scope user --transport stdio labtender --";
  return (
    'mkdir -p "$HOME/Labtender" &&\n' +
    `${command} ${binary} --url ${base.value} --mode ${mode.value} --root "$HOME/Labtender"`
  );
});
onMounted(async () => {
  const timer = window.setTimeout(() => controller.abort(), 3500);
  try {
    const response = await fetch("/manage/nodes", {
      signal: controller.signal,
      cache: "no-store",
    });
    if (!response.ok) return;
    const rows = await response.json();
    const url = rows.find((n: { local: boolean }) => n.local)?.network
      ?.dashboardUrl;
    // Never paste an untrusted string from a node into a shell command.
    if (
      typeof url === "string" &&
      /^http:\/\/[a-z0-9][a-z0-9-]{0,62}\.local:[1-9]\d{0,4}\/$/i.test(url)
    ) {
      base.value = new URL(url).origin;
    }
  } catch {
    /* Current origin also works without mDNS. */
  } finally {
    clearTimeout(timer);
    loading.value = false;
  }
});
onUnmounted(() => controller.abort());
</script>

<template>
  <section class="agent" aria-labelledby="agent-title">
    <div class="intro">
      <div class="symbol"><Bot aria-hidden="true" /></div>
      <div class="lead">
        <h2 id="agent-title">连接 Labtender</h2>
        <p>
          {{
            plugin
              ? "MCP 在看板上运行。插件负责连接和本机文件上传。"
              : "查询可直连，上传文件需本机工具。"
          }}
        </p>
      </div>
      <div role="radiogroup" aria-label="客户端" class="switcher clients">
        <label
          v-for="item in clients"
          :key="item"
          :class="{ chosen: client === item }"
        >
          <input
            v-model="client"
            name="agent-client"
            type="radio"
            :value="item"
          />{{ item }}
        </label>
      </div>
    </div>
    <ol v-if="plugin" class="onboarding">
      <li>
        <h3>添加 GitHub 仓库</h3>
        <p>打开 Codex 的「插件」，添加以下仓库作为插件来源。</p>
        <SetupCommand text="EkilyHQ/labtender" label="GitHub 仓库" />
      </li>
      <li>
        <h3>安装 Labtender</h3>
        <p>在「Ekily Lab」中安装 Labtender，再点「设置」。</p>
        <p class="hint">
          没有看到设置入口时，可以对 Codex 说「请用 Labtender 配置看板连接」。
        </p>
      </li>
      <li>
        <h3>填写看板地址，选择权限</h3>
        <p>把下面的地址粘贴到 Codex 表单。提交后看到设备数量，连接就完成了。</p>
        <p v-if="loading" role="status">正在读取看板网址…</p>
        <SetupCommand v-else :text="base" label="看板地址" />
        <p v-if="props.demo" class="hint">
          模拟看板仅供查询。连接实际设备时请换用工作室看板网址。
        </p>
        <p v-else-if="!loading && base.startsWith('http://127.')" class="hint">
          从其他电脑连接时，请将本机地址替换为能访问的看板网址。
        </p>
        <p class="permissions">
          <ShieldCheck aria-hidden="true" />
          <span
            >默认只读。选「可排队」或「可开印」后，仅可上传 ~/Labtender
            内的文件。每次开印都要单独确认。</span
          >
        </p>
      </li>
    </ol>
    <ol v-else>
      <li>
        <h3>选择权限</h3>
        <div class="choices">
          <div role="radiogroup" aria-label="工具权限" class="switcher">
            <label
              v-for="item in modes"
              :key="item.id"
              :class="{ chosen: mode === item.id }"
            >
              <input
                v-model="mode"
                name="agent-mode"
                type="radio"
                :value="item.id"
              />{{ item.label }}
            </label>
          </div>
        </div>
        <p class="permissions" aria-live="polite">
          <ShieldCheck aria-hidden="true" />{{
            modes.find((m) => m.id === mode)?.note
          }}
        </p>
      </li>
      <li v-if="mode !== 'read'">
        <div class="download">
          <h3>安装本机上传工具</h3>
          <a
            href="/assets/labtender-mcp.zip"
            class="primary"
            download="labtender-mcp.zip"
            ><Download aria-hidden="true" />下载安装包</a
          >
        </div>
        <p>
          在智能体所在的 Mac 或 Linux 电脑上使用 Python 3.11 或更高版本。将 ZIP
          存入下载文件夹，在终端运行以下命令。
        </p>
        <SetupCommand :text="install" label="安装命令" />
      </li>
      <li>
        <h3>连接看板</h3>
        <p v-if="loading" role="status">正在读取看板网址…</p>
        <SetupCommand v-else :text="register" label="连接命令" />
        <p v-if="mode !== 'read'" class="hint">
          只允许上传 ~/Labtender 中的文件。{{
            mode === "print" ? "客户端需支持 MCP 确认表单。" : ""
          }}
        </p>
        <p v-if="props.demo" class="hint">
          模拟看板仅供查询。连接实际设备时请换用工作室看板网址。
        </p>
        <p v-else-if="base.startsWith('http://127.')" class="hint">
          从其他电脑连接时，请将本机地址替换为能访问的看板网址。
        </p>
      </li>
      <li>
        <h3>验证连接</h3>
        <p>
          重启
          {{ client }}
          后打开新会话，发送下面这句话。能看到设备列表就连接成功了。
        </p>
        <SetupCommand
          text="用 Labtender 列出设备和在线状态，只查询，不发送任务。"
          label="验证提示词"
        />
      </li>
    </ol>
  </section>
</template>
<style scoped>
.agent {
  padding: 0 clamp(18px, 2vw, 30px);
  overflow: hidden;
}
.intro,
.download,
.symbol,
.primary,
.choices,
.switcher,
.permissions {
  display: flex;
  align-items: center;
}
.clients {
  margin-inline-start: auto;
}
.intro {
  flex-wrap: wrap;
  gap: 13px;
  padding: 21px 0;
  border-bottom: 1px solid var(--line);
}
.symbol {
  height: 44px;
  width: 44px;
  flex: none;
  justify-content: center;
  background: var(--accent-soft);
  color: var(--accent);
  border-radius: 14px;
}
.symbol svg {
  height: 25px;
  width: 25px;
}
h2 {
  margin: 0;
  font-size: 19px;
}
h3 {
  font-size: 15px;
  line-height: 24px;
}
p {
  font-size: 13px;
  color: var(--sub);
  margin: 5px 0 11px;
  line-height: 1.6;
}
.lead p {
  margin: 2px 0 0;
}
.primary {
  margin-left: auto;
  padding: 8px 12px;
  text-decoration: none;
  gap: 7px;
  justify-content: center;
  flex: none;
}
.primary:hover {
  background: var(--button-hover);
}
ol {
  counter-reset: step;
  margin: 21px 0 24px;
  padding: 0;
  list-style: none;
}
li {
  counter-increment: step;
  position: relative;
  padding-left: 38px;
}
li + li {
  margin-top: 21px;
}
li::before {
  content: counter(step);
  top: 0;
  left: 0;
  position: absolute;
  display: grid;
  place-items: center;
  color: var(--accent);
  background: var(--accent-soft);
  font-size: 13px;
  font-weight: 680;
  width: 24px;
  height: 24px;
  border-radius: 50%;
}
li:not(:last-child)::after {
  content: "";
  left: 11.5px;
  position: absolute;
  top: 30px;
  bottom: -15px;
  width: 1px;
  background: var(--line);
}
.choices {
  gap: 10px 16px;
  flex-wrap: wrap;
  margin: 10px 0;
}
.switcher {
  border-radius: 11px;
  background: var(--bg);
  padding: 3px;
  gap: 2px;
}
.switcher label {
  position: relative;
  display: flex;
  justify-content: center;
  flex: 1;
  align-items: center;
  padding: 7px 14px;
  font-size: 13px;
  white-space: nowrap;
  border-radius: 8px;
  color: var(--sub);
  font-weight: 550;
  cursor: pointer;
}
.switcher label.chosen {
  color: var(--accent);
  background: var(--card);
  box-shadow: var(--selection-shadow);
}
.switcher input {
  appearance: none;
  position: absolute;
  inset: 0;
  cursor: pointer;
  margin: 0;
  width: 100%;
  height: 100%;
  border-radius: inherit;
}
.switcher label:has(:focus-visible) {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}
.permissions {
  gap: 5px;
  align-items: flex-start;
}
.onboarding .permissions {
  margin: 12px 0 0;
}
.onboarding :deep(.snippet) {
  display: flex;
  align-items: center;
  gap: 8px;
}
.onboarding li:nth-child(2) p:first-of-type {
  margin-bottom: 0;
}
.permissions svg {
  flex: none;
  width: 15px;
  height: 15px;
  margin-top: 3px;
  color: var(--accent);
}
.hint {
  font-size: 12px;
  margin: 7px 0 0;
}
@media (max-width: 610px) {
  .intro {
    display: grid;
    grid-template-columns: auto minmax(0, 1fr);
    gap: 11px;
  }
  .clients {
    grid-column: 1/-1;
  }
  .primary {
    font-size: 12px;
    padding: 6px 8px;
  }
  .switcher {
    width: 100%;
  }
  .switcher label {
    flex-basis: auto;
    padding: 8px 4px;
    font-size: 12px;
  }
  li {
    padding-left: 0;
  }
  li h3 {
    padding-left: 32px;
  }
  li:not(:last-child)::after {
    display: none;
  }
  .agent {
    padding: 0 14px;
  }
}
</style>
