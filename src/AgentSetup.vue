<script setup lang="ts">
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { computed, ref } from "vue";
import { Bot, Download, ShieldCheck } from "@lucide/vue";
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
const base = ref(
  props.embedded && ["localhost", "127.0.0.1"].includes(location.hostname)
    ? location.origin
    : fallback,
);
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
</script>

<template>
  <Card
    as="section"
    size="panel"
    class="agent overflow-hidden"
    aria-labelledby="agent-title"
  >
    <div class="intro flex-wrap border-b border-b-border">
      <div
        class="symbol h-11 w-11 flex-none justify-center bg-accent text-accent-foreground rounded-lg"
      >
        <Bot aria-hidden="true" />
      </div>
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
        <SetupCommand :text="base" label="看板地址" />
        <p v-if="props.demo" class="hint">
          MCP 仅限本机。模拟看板仅供查询，操作实际设备请使用本机正式版。
        </p>
        <p v-else class="hint">
          MCP 仅限本机。在运行智能体的电脑上启动 Labtender
          并加入工作室，即可操作其他主机的设备。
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
        <div class="choices gap-x-4 gap-y-2.5 flex-wrap mx-0 my-2.5">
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
          <Button
            as="a"
            href="/assets/labtender-mcp.zip"
            class="ms-auto max-[610px]:px-2 max-[610px]:text-2xs"
            download="labtender-mcp.zip"
            ><Download aria-hidden="true" />下载安装包</Button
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
        <SetupCommand :text="register" label="连接命令" />
        <p v-if="mode !== 'read'" class="hint">
          只允许上传 ~/Labtender 中的文件。{{
            mode === "print" ? "客户端需支持 MCP 确认表单。" : ""
          }}
        </p>
        <p v-if="props.demo" class="hint">
          MCP 仅限本机。模拟看板仅供查询，操作实际设备请使用本机正式版。
        </p>
        <p v-else class="hint">
          MCP 仅限本机。在运行智能体的电脑上启动 Labtender
          并加入工作室，即可操作其他主机的设备。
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
  </Card>
</template>
<style scoped>
.agent {
  padding: 0 clamp(18px, 2vw, 30px);
}
.intro,
.download,
.symbol,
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
  gap: 13px;
  padding: 21px 0;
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
  color: var(--muted-foreground);
  margin: 5px 0 11px;
  line-height: 1.6;
}
.lead p {
  margin: 2px 0 0;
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
  color: var(--accent-foreground);
  background: var(--accent);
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
  background: var(--border);
}
.switcher {
  border-radius: 11px;
  background: var(--background);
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
  color: var(--muted-foreground);
  font-weight: 550;
  cursor: pointer;
}
.switcher label.chosen {
  color: var(--accent-foreground);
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
  outline: 2px solid var(--accent-foreground);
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
  color: var(--accent-foreground);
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
