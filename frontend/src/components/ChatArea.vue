<script setup lang="ts">
import DOMPurify from "dompurify";
import { marked } from "marked";
import { computed, nextTick, onBeforeUnmount, reactive, ref, watch } from "vue";
import {
  clearMessages,
  listMessages,
  streamChat,
  type ChatStreamHandle,
} from "../services/api";
import type {
  Credential,
  DocumentItem,
  Project,
  StoredMessage,
  StoredSource,
} from "../types/api";

marked.setOptions({
  gfm: true,
  breaks: true,
});

interface UiMessage extends StoredMessage {
  error?: string;
}

const props = defineProps<{
  project: Project | null;
  documents: DocumentItem[];
  selectedFilenames: string[];
  activeCredential: Credential | null;
}>();

const messages = ref<UiMessage[]>([]);
const loadingHistory = ref(false);
const historyError = ref<string | null>(null);
const isStreaming = ref(false);
const statusMessage = ref<string | null>(null);
const draftInput = ref("");

const expandedDrawers = reactive<Record<string, boolean>>({});
const scrollContainerRef = ref<HTMLElement | null>(null);
const isNearBottom = ref(true);
const showJumpToLatest = ref(false);

let activeStream: ChatStreamHandle | null = null;
let loadSequence = 0;

const readyDocuments = computed(() =>
  props.documents.filter((d) => d.status === "ready")
);

const readyCount = computed(() => readyDocuments.value.length);

const selectedReadyFilenames = computed(() => {
  const readySet = new Set(readyDocuments.value.map((d) => d.filename));
  return props.selectedFilenames.filter((f) => readySet.has(f));
});

const selectedCount = computed(() => selectedReadyFilenames.value.length);

const disabledReason = computed<string | null>(() => {
  if (!props.project) {
    return "Create or select a project to begin.";
  }
  if (readyCount.value === 0) {
    return "Upload and wait for at least one manual to finish indexing.";
  }
  if (selectedCount.value === 0) {
    return "Select at least one manual in the sidebar to query.";
  }
  if (!props.activeCredential) {
    return "Save an API credential in the sidebar settings.";
  }
  return null;
});

function renderMarkdown(raw: string): string {
  const parsed = marked.parse(raw, { async: false }) as string;
  return DOMPurify.sanitize(parsed);
}

function checkNearBottom(): boolean {
  const el = scrollContainerRef.value;
  if (!el) return true;
  return el.scrollHeight - el.scrollTop - el.clientHeight <= 80;
}

function onScroll() {
  const near = checkNearBottom();
  isNearBottom.value = near;
  if (near) {
    showJumpToLatest.value = false;
  }
}

async function scrollToBottom(force = false) {
  await nextTick();
  const el = scrollContainerRef.value;
  if (!el) return;
  if (force || isNearBottom.value) {
    el.scrollTop = el.scrollHeight;
    isNearBottom.value = true;
    showJumpToLatest.value = false;
  }
}

function abortActiveStream() {
  if (activeStream) {
    activeStream.abort();
    activeStream = null;
  }
  isStreaming.value = false;
  statusMessage.value = null;
}

function resetDrawerMap() {
  for (const key of Object.keys(expandedDrawers)) {
    delete expandedDrawers[key];
  }
}

async function loadProjectHistory(projectId: string | null) {
  abortActiveStream();
  loadSequence += 1;
  const seq = loadSequence;
  historyError.value = null;
  resetDrawerMap();

  if (!projectId) {
    messages.value = [];
    loadingHistory.value = false;
    return;
  }

  loadingHistory.value = true;
  messages.value = [];
  try {
    const res = await listMessages(projectId);
    if (seq !== loadSequence) return;
    messages.value = res.messages;
    await scrollToBottom(true);
  } catch (err) {
    if (seq !== loadSequence) return;
    historyError.value =
      err instanceof Error ? err.message : "Failed to load chat history.";
  } finally {
    if (seq === loadSequence) {
      loadingHistory.value = false;
    }
  }
}

watch(
  () => props.project?.id ?? null,
  (projectId) => {
    void loadProjectHistory(projectId);
  },
  { immediate: true }
);

onBeforeUnmount(() => {
  abortActiveStream();
});

async function handleClearHistory() {
  if (!props.project || isStreaming.value) return;
  if (!window.confirm("Delete all chat history for this project?")) {
    return;
  }
  const projectId = props.project.id;
  await clearMessages(projectId);
  if (props.project?.id === projectId) {
    messages.value = [];
    resetDrawerMap();
  }
}

function toggleDrawer(messageId: string) {
  expandedDrawers[messageId] = !expandedDrawers[messageId];
}

function uniqueSourceBadges(sources: StoredSource[] | null): StoredSource[] {
  if (!sources) return [];
  const seen = new Set<string>();
  const out: StoredSource[] = [];
  for (const s of sources) {
    const key = `${s.source}:${s.page}`;
    if (!seen.has(key)) {
      seen.add(key);
      out.push(s);
    }
  }
  return out;
}

async function sendMessageText(rawText: string) {
  const project = props.project;
  const text = rawText.trim();
  if (!project || !text || isStreaming.value || disabledReason.value) {
    return;
  }

  const targetProjectId = project.id;
  let userMsgId = `temp-user-${Date.now()}`;
  const userMsg: UiMessage = {
    id: userMsgId,
    role: "user",
    content: text,
    sources: null,
    model: null,
    created_at: new Date().toISOString(),
  };
  messages.value.push(userMsg);

  let assistantMsgId: string | null = null;
  const ensureAssistantMsg = (): UiMessage => {
    if (assistantMsgId) {
      const existing = messages.value.find((m) => m.id === assistantMsgId);
      if (existing) return existing;
    }
    assistantMsgId = `temp-assistant-${Date.now()}`;
    const placeholder: UiMessage = {
      id: assistantMsgId,
      role: "assistant",
      content: "",
      sources: [],
      model: props.activeCredential?.model || null,
      created_at: new Date().toISOString(),
    };
    messages.value.push(placeholder);
    return placeholder;
  };

  isStreaming.value = true;
  statusMessage.value = "Starting...";
  showJumpToLatest.value = false;
  await scrollToBottom(true);

  const handle = streamChat(
    targetProjectId,
    {
      message: text,
      selected_filenames: selectedReadyFilenames.value,
      credential_id: props.activeCredential?.id ?? null,
    },
    (event) => {
      if (props.project?.id !== targetProjectId) {
        return;
      }

      if (event.type === "meta") {
        if (event.user_message_id) {
          const target = messages.value.find((m) => m.id === userMsgId);
          if (target) {
            target.id = event.user_message_id;
            userMsgId = event.user_message_id;
          }
        }
        if (event.assistant_message_id) {
          const assistant = ensureAssistantMsg();
          const oldId = assistant.id;
          assistant.id = event.assistant_message_id;
          assistantMsgId = event.assistant_message_id;
          if (event.model !== undefined) {
            assistant.model = event.model;
          }
          if (expandedDrawers[oldId] !== undefined) {
            expandedDrawers[assistant.id] = expandedDrawers[oldId];
            delete expandedDrawers[oldId];
          }
        }
      } else if (event.type === "status") {
        statusMessage.value = event.message;
      } else if (event.type === "sources") {
        const assistant = ensureAssistantMsg();
        assistant.sources = event.sources;
        if (isNearBottom.value) {
          void scrollToBottom();
        }
      } else if (event.type === "token") {
        statusMessage.value = null;
        const assistant = ensureAssistantMsg();
        assistant.content += event.content;
        if (isNearBottom.value) {
          void scrollToBottom();
        } else {
          showJumpToLatest.value = true;
        }
      } else if (event.type === "done") {
        statusMessage.value = null;
        if (assistantMsgId) {
          const assistant = messages.value.find((m) => m.id === assistantMsgId);
          if (assistant && assistant.sources && assistant.sources.length > 0) {
            expandedDrawers[assistant.id] = true;
          }
        }
      } else if (event.type === "error") {
        statusMessage.value = null;
        if (assistantMsgId) {
          const idx = messages.value.findIndex((m) => m.id === assistantMsgId);
          if (idx !== -1 && !messages.value[idx].content.trim()) {
            messages.value.splice(idx, 1);
            assistantMsgId = null;
          }
        }
        const u = messages.value.find((m) => m.id === userMsgId);
        if (u) {
          u.error = event.message;
        }
      }
    }
  );

  activeStream = handle;
  try {
    await handle.done;
  } finally {
    if (activeStream === handle) {
      activeStream = null;
      isStreaming.value = false;
      statusMessage.value = null;
    }
  }
}

function onSubmit() {
  const text = draftInput.value.trim();
  if (!text || disabledReason.value || isStreaming.value) return;
  draftInput.value = "";
  void sendMessageText(text);
}

function retryMessage(msg: UiMessage) {
  if (isStreaming.value || disabledReason.value) return;
  msg.error = undefined;
  void sendMessageText(msg.content);
}
</script>

<template>
  <main class="flex-1 flex flex-col min-w-0 h-full bg-base relative">
    <!-- Header -->
    <header
      class="shrink-0 border-b border-border bg-base px-6 py-3 flex flex-wrap items-center justify-between gap-3"
    >
      <div class="min-w-0">
        <h2 class="text-sm font-semibold text-ink-primary truncate">
          {{ project ? project.name : "No Project Selected" }}
        </h2>
        <div class="flex flex-wrap items-center gap-3 mt-0.5">
          <span class="font-mono text-xs text-ink-tertiary">
            scope:{{ selectedCount }}/{{ readyCount }}
          </span>
          <span
            v-if="activeCredential?.model"
            class="font-mono text-xs px-1.5 py-0.5 rounded border border-border bg-surface text-ink-secondary"
          >
            {{ activeCredential.model }}
          </span>
        </div>
      </div>

      <button
        v-if="project"
        type="button"
        @click="handleClearHistory"
        :disabled="isStreaming || messages.length === 0"
        class="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md border border-border bg-transparent text-xs font-medium text-ink-secondary hover:text-red-400 hover:border-red-500/40 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
      >
        <svg
          class="w-3.5 h-3.5"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="1.5"
        >
          <path
            stroke-linecap="round"
            stroke-linejoin="round"
            d="M3 6h18M8 6V4h8v2m-9 0 1 14h8l1-14"
          />
        </svg>
        Clear history
      </button>
    </header>

    <!-- Message List -->
    <div
      ref="scrollContainerRef"
      @scroll="onScroll"
      class="flex-1 overflow-y-auto px-4 md:px-8 py-6 space-y-5"
    >
      <!-- Loading State -->
      <div v-if="loadingHistory" class="max-w-3xl mx-auto py-4">
        <p class="font-mono text-xs text-ink-tertiary">Loading history…</p>
      </div>

      <div
        v-else-if="historyError"
        class="max-w-3xl mx-auto rounded-md border border-red-500/40 bg-surface p-3 text-xs text-red-400"
      >
        {{ historyError }}
      </div>

      <!-- Empty State -->
      <div
        v-else-if="messages.length === 0"
        class="h-full flex flex-col items-center justify-center text-center max-w-md mx-auto py-12"
      >
        <p class="text-sm font-medium text-ink-primary">
          {{
            project
              ? "Ask a question about your project manuals"
              : "Create a project in the sidebar to get started"
          }}
        </p>
        <p class="text-xs text-ink-tertiary mt-1.5 leading-relaxed">
          Hybrid retrieval (Dense E5 + BM25) with multilingual reranking and inline page citations.
        </p>
      </div>

      <!-- Messages -->
      <div v-else class="max-w-3xl mx-auto space-y-5">
        <div
          v-for="msg in messages"
          :key="msg.id"
          class="flex flex-col"
          :class="msg.role === 'user' ? 'items-end' : 'items-start'"
        >
          <!-- User Bubble -->
          <div v-if="msg.role === 'user'" class="max-w-xl space-y-1.5">
            <div
              class="rounded-md border border-border bg-zinc-800 px-3.5 py-2.5 text-sm text-ink-primary whitespace-pre-wrap"
            >
              {{ msg.content }}
            </div>
            <div
              v-if="msg.error"
              class="rounded-md border border-red-500/40 bg-surface px-3 py-2 text-xs text-red-400 flex items-center justify-between gap-3"
            >
              <span class="break-words">{{ msg.error }}</span>
              <button
                type="button"
                @click="retryMessage(msg)"
                :disabled="isStreaming || !!disabledReason"
                class="shrink-0 px-2.5 py-1 rounded-md bg-ink-primary text-base font-medium text-xs disabled:opacity-40"
              >
                Retry
              </button>
            </div>
          </div>

          <!-- Assistant Bubble -->
          <div v-else class="w-full space-y-2">
            <!-- Citation cards above answer -->
            <div
              v-if="msg.sources && msg.sources.length > 0"
              class="flex flex-wrap gap-1.5"
            >
              <span
                v-for="(src, idx) in uniqueSourceBadges(msg.sources)"
                :key="`${src.parent_id}-${idx}`"
                class="inline-flex items-center px-1.5 py-0.5 rounded border border-transparent hover:border-border font-mono text-xs text-ink-secondary transition-colors"
              >
                [{{ src.source }} · page {{ src.page }}]
              </span>
            </div>

            <div
              class="rounded-md border border-border bg-surface px-4 py-3 space-y-2"
            >
              <div class="flex items-center justify-between gap-2">
                <span class="font-mono text-xs text-ink-tertiary">
                  assistant
                </span>
                <span
                  v-if="msg.model"
                  class="font-mono text-xs text-ink-tertiary"
                >
                  {{ msg.model }}
                </span>
              </div>

              <div
                v-if="msg.content"
                class="markdown-body"
                v-html="renderMarkdown(msg.content)"
              ></div>
              <div v-else class="font-mono text-xs text-ink-tertiary">
                Generating answer...
              </div>
            </div>

            <!-- Excerpt Drawer (plain disclosure, no nested card) -->
            <div
              v-if="msg.sources && msg.sources.length > 0"
              class="border-t border-border pt-1.5"
            >
              <button
                type="button"
                @click="toggleDrawer(msg.id)"
                class="w-full py-1 text-left font-mono text-xs text-ink-secondary hover:text-ink-primary flex items-center justify-between"
              >
                <span>
                  View retrieved manual excerpts ({{ msg.sources.length }})
                </span>
                <span class="text-ink-tertiary">
                  {{ expandedDrawers[msg.id] ? "[-]" : "[+]" }}
                </span>
              </button>

              <div
                v-if="expandedDrawers[msg.id]"
                class="mt-2 border-t border-border divide-y divide-border"
              >
                <div
                  v-for="(src, sIdx) in msg.sources"
                  :key="`${src.parent_id}-${sIdx}`"
                  class="py-2.5 space-y-1.5"
                >
                  <div class="font-mono text-xs text-ink-secondary">
                    [{{ src.source }} · Page {{ src.page }}]
                  </div>
                  <pre
                    class="font-mono text-xs text-ink-secondary whitespace-pre-wrap break-words bg-base border border-border rounded-none p-2.5 overflow-x-auto"
                  >{{ src.snippet }}</pre>
                </div>
              </div>
            </div>
          </div>
        </div>

        <!-- Live Status (spinner + mono text, no filled bg, no pulse) -->
        <div v-if="statusMessage" class="flex items-center">
          <div class="inline-flex items-center gap-2 py-1 font-mono text-xs text-ink-secondary">
            <span
              class="w-3 h-3 border border-ink-secondary border-t-transparent rounded-full animate-spin"
            ></span>
            <span>{{ statusMessage }}</span>
          </div>
        </div>
      </div>
    </div>

    <!-- Jump to latest button -->
    <button
      v-if="showJumpToLatest"
      type="button"
      @click="scrollToBottom(true)"
      class="absolute bottom-28 right-6 z-10 rounded-md border border-border bg-surface px-3 py-1.5 font-mono text-xs text-ink-primary hover:border-ink-tertiary shadow-subtle"
    >
      ↓ Jump to latest
    </button>

    <!-- Composer -->
    <footer class="shrink-0 border-t border-border bg-base px-4 md:px-8 py-3 space-y-2">
      <div
        v-if="disabledReason"
        class="max-w-3xl mx-auto text-xs text-ink-secondary border border-border bg-surface rounded-md px-3 py-1.5"
      >
        {{ disabledReason }}
      </div>

      <form
        @submit.prevent="onSubmit"
        class="max-w-3xl mx-auto flex items-end gap-2"
      >
        <textarea
          v-model="draftInput"
          rows="2"
          :disabled="!!disabledReason || isStreaming"
          @keydown.enter.exact.prevent="onSubmit"
          placeholder="Ask about wiring, torque specs, error codes, or procedures..."
          class="flex-1 resize-none rounded border border-border bg-surface px-3 py-2 text-sm text-ink-primary placeholder:text-ink-tertiary disabled:opacity-50"
        ></textarea>

        <button
          type="submit"
          :disabled="!!disabledReason || isStreaming || !draftInput.trim()"
          class="px-4 py-2 rounded-md bg-ink-primary hover:bg-ink-secondary text-sm font-medium text-base disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
        >
          {{ isStreaming ? "Streaming..." : "Send" }}
        </button>
      </form>

      <p class="max-w-3xl mx-auto text-xs text-ink-tertiary text-center">
        Answers only from selected manuals. History is saved per project.
      </p>
    </footer>
  </main>
</template>
