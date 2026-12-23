<script setup lang="ts">
import { reactive, ref } from "vue";
import {
  createCredential,
  deleteCredential,
  fetchCredentialModels,
  previewModels,
  setDefaultCredential,
  updateCredential,
} from "../services/api";
import type { Credential, ProviderPreset } from "../types/api";

const props = defineProps<{
  credentials: Credential[];
}>();

const emit = defineEmits<{
  (e: "credentialsUpdated", value: Credential[]): void;
}>();

type Mode = "list" | "create" | "edit";

const mode = ref<Mode>("list");
const editingId = ref<string | null>(null);
const showKey = ref(false);
const busy = ref(false);
const error = ref<string | null>(null);

const models = ref<string[]>([]);
const modelsLoading = ref(false);
const modelsError = ref<string | null>(null);
const customModel = ref(false);

const CUSTOM_MODEL_VALUE = "__custom__";

function resetModelState() {
  models.value = [];
  modelsError.value = null;
  modelsLoading.value = false;
  customModel.value = false;
}

const form = reactive({
  name: "",
  preset: "deepseek" as ProviderPreset,
  baseUrl: "",
  apiKey: "",
  model: "",
  isDefault: false,
});

const PRESETS: Record<
  ProviderPreset,
  { label: string; baseUrl: string; defaultModel: string }
> = {
  openrouter: {
    label: "OpenRouter",
    baseUrl: "https://openrouter.ai/api/v1",
    defaultModel: "deepseek/deepseek-chat",
  },
  deepseek: {
    label: "DeepSeek Official",
    baseUrl: "https://api.deepseek.com",
    defaultModel: "deepseek-chat",
  },
  openai: {
    label: "OpenAI Official",
    baseUrl: "https://api.openai.com/v1",
    defaultModel: "gpt-4o-mini",
  },
  custom: {
    label: "Custom",
    baseUrl: "",
    defaultModel: "",
  },
};

function presetLabel(preset: ProviderPreset): string {
  return PRESETS[preset]?.label ?? preset;
}

function startCreate() {
  const first = props.credentials.length === 0;
  form.name = "";
  form.preset = "deepseek";
  form.baseUrl = PRESETS.deepseek.baseUrl;
  form.apiKey = "";
  form.model = PRESETS.deepseek.defaultModel;
  form.isDefault = first;
  editingId.value = null;
  showKey.value = false;
  error.value = null;
  resetModelState();
  mode.value = "create";
}

function startEdit(cred: Credential) {
  form.name = cred.name;
  form.preset = cred.preset;
  form.baseUrl = cred.base_url ?? "";
  form.apiKey = ""; // blank = keep the stored key
  form.model = cred.model;
  form.isDefault = cred.is_default;
  editingId.value = cred.id;
  showKey.value = false;
  error.value = null;
  resetModelState();
  mode.value = "edit";
  void loadModels();
}

function cancelForm() {
  mode.value = "list";
  error.value = null;
  resetModelState();
}

function onPresetChange(preset: ProviderPreset) {
  const cfg = PRESETS[preset];
  form.preset = preset;
  if (preset !== "custom") {
    form.baseUrl = cfg.baseUrl;
    form.model = cfg.defaultModel;
  }
  models.value = [];
  modelsError.value = null;
  customModel.value = false;
}

async function loadModels() {
  if (modelsLoading.value) return;
  const apiKey = form.apiKey.trim();
  const useStoredKey = mode.value === "edit" && !!editingId.value && !apiKey;
  if (!useStoredKey && !apiKey) {
    models.value = [];
    modelsError.value = "Enter an API key first, then load models.";
    return;
  }

  modelsLoading.value = true;
  modelsError.value = null;
  try {
    models.value = useStoredKey
      ? await fetchCredentialModels(editingId.value!)
      : await previewModels({ baseUrl: form.baseUrl.trim(), apiKey });
    if (!form.model && models.value.length > 0) {
      form.model = models.value[0];
      customModel.value = false;
    } else if (form.model && !models.value.includes(form.model)) {
      customModel.value = true;
    }
  } catch (err) {
    models.value = [];
    customModel.value = true;
    modelsError.value =
      err instanceof Error ? err.message : "Failed to load models.";
  } finally {
    modelsLoading.value = false;
  }
}

function onModelSelect(event: Event) {
  const value = (event.target as HTMLSelectElement).value;
  if (value === CUSTOM_MODEL_VALUE) {
    customModel.value = true;
    form.model = "";
  } else {
    customModel.value = false;
    form.model = value;
  }
}

async function submitForm() {
  const name = form.name.trim();
  const apiKey = form.apiKey.trim();
  if (busy.value) return;
  if (!name) {
    error.value = "Profile name is required.";
    return;
  }
  if (mode.value === "create" && !apiKey) {
    error.value = "API key is required.";
    return;
  }

  busy.value = true;
  error.value = null;
  try {
    const list =
      mode.value === "create"
        ? await createCredential({
            name,
            preset: form.preset,
            api_key: apiKey,
            base_url: form.baseUrl.trim(),
            model: form.model.trim(),
            is_default: form.isDefault,
          })
        : await updateCredential(editingId.value!, {
            name,
            preset: form.preset,
            api_key: apiKey || undefined,
            base_url: form.baseUrl.trim(),
            model: form.model.trim(),
          });
    emit("credentialsUpdated", list);
    mode.value = "list";
    resetModelState();
  } catch (err) {
    error.value = err instanceof Error ? err.message : "Failed to save credential.";
  } finally {
    busy.value = false;
  }
}

async function makeDefault(cred: Credential) {
  if (cred.is_default || busy.value) return;
  busy.value = true;
  error.value = null;
  try {
    emit("credentialsUpdated", await setDefaultCredential(cred.id));
  } catch (err) {
    error.value =
      err instanceof Error ? err.message : "Failed to switch credential.";
  } finally {
    busy.value = false;
  }
}

async function removeCredential(cred: Credential) {
  if (busy.value) return;
  if (!window.confirm(`Delete credential "${cred.name}"?`)) return;
  busy.value = true;
  error.value = null;
  try {
    const list = await deleteCredential(cred.id);
    emit("credentialsUpdated", list);
    if (editingId.value === cred.id) {
      mode.value = "list";
      resetModelState();
    }
  } catch (err) {
    error.value =
      err instanceof Error ? err.message : "Failed to delete credential.";
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <section class="border-t border-border bg-base p-4 space-y-3">
    <div class="flex items-center justify-between">
      <h2 class="text-xs font-medium uppercase tracking-wider text-ink-secondary">
        LLM Credentials
      </h2>
      <span class="font-mono text-xs text-ink-tertiary">
        {{ credentials.length }} saved
      </span>
    </div>

    <p
      v-if="error"
      class="text-xs text-red-400 border border-red-500/40 bg-surface rounded-md px-2.5 py-1.5"
    >
      {{ error }}
    </p>

    <!-- Credential list -->
    <template v-if="mode === 'list'">
      <p v-if="credentials.length === 0" class="text-xs leading-relaxed text-ink-tertiary">
        No credentials saved yet. Add a provider profile to start chatting —
        keys are stored encrypted in the backend database.
      </p>

      <ul v-else class="space-y-1.5">
        <li
          v-for="cred in credentials"
          :key="cred.id"
          class="rounded-md border px-2.5 py-2 flex items-center justify-between gap-2"
          :class="
            cred.is_default
              ? 'border-accent bg-surface'
              : 'border-border bg-base'
          "
        >
          <div class="min-w-0">
            <div class="flex items-center gap-1.5">
              <span class="text-xs font-medium text-ink-primary truncate">
                {{ cred.name }}
              </span>
              <span
                v-if="cred.is_default"
                class="font-mono text-[10px] px-1 py-px rounded border border-accent text-ink-secondary shrink-0"
              >
                default
              </span>
            </div>
            <p class="font-mono text-[10px] text-ink-tertiary truncate mt-0.5">
              {{ presetLabel(cred.preset) }} · {{ cred.api_key_masked
              }}<template v-if="cred.model"> · {{ cred.model }}</template>
            </p>
          </div>

          <div class="flex items-center gap-1 shrink-0">
            <button
              v-if="!cred.is_default"
              type="button"
              @click="makeDefault(cred)"
              :disabled="busy"
              class="px-2 py-1 rounded border border-border text-[11px] font-medium text-ink-secondary hover:text-ink-primary disabled:opacity-40"
            >
              Use
            </button>
            <button
              type="button"
              @click="startEdit(cred)"
              :disabled="busy"
              class="px-2 py-1 rounded border border-border text-[11px] font-medium text-ink-secondary hover:text-ink-primary disabled:opacity-40"
            >
              Edit
            </button>
            <button
              type="button"
              @click="removeCredential(cred)"
              :disabled="busy"
              title="Delete credential"
              class="px-2 py-1 rounded border border-border text-[11px] font-medium text-ink-tertiary hover:text-red-400 hover:border-red-500/40 disabled:opacity-40"
            >
              ✕
            </button>
          </div>
        </li>
      </ul>

      <button
        type="button"
        @click="startCreate"
        :disabled="busy"
        class="w-full px-2.5 py-1.5 rounded-md border border-border bg-base text-xs font-medium text-ink-secondary hover:text-ink-primary disabled:opacity-40 transition-colors"
      >
        + Add credential
      </button>

      <p class="text-xs leading-relaxed text-ink-tertiary border-t border-border pt-2.5">
        Queries are billed to the active credential's API key. Each question uses up to 2 short grading calls + 1 answer call.
      </p>
    </template>

    <!-- Create / edit form -->
    <form v-else @submit.prevent="submitForm" class="space-y-2.5">
      <div class="grid grid-cols-2 gap-1.5">
        <button
          v-for="(meta, key) in PRESETS"
          :key="key"
          type="button"
          @click="onPresetChange(key)"
          class="px-2.5 py-1.5 rounded-md text-xs font-medium border transition-colors text-left truncate"
          :class="
            form.preset === key
              ? 'border-accent bg-surface text-ink-primary'
              : 'border-border bg-base text-ink-secondary hover:text-ink-primary'
          "
        >
          {{ meta.label }}
        </button>
      </div>

      <div>
        <label class="block text-xs font-medium text-ink-secondary mb-1">
          Profile Name
        </label>
        <input
          v-model="form.name"
          type="text"
          placeholder="Work OpenRouter"
          class="w-full rounded border border-border bg-surface px-2.5 py-1.5 text-xs text-ink-primary placeholder:text-ink-tertiary"
        />
      </div>

      <div>
        <label class="block text-xs font-medium text-ink-secondary mb-1">
          Base URL
        </label>
        <input
          v-model="form.baseUrl"
          type="text"
          placeholder="https://api.openai.com/v1"
          class="w-full rounded border border-border bg-surface px-2.5 py-1.5 font-mono text-xs text-ink-primary placeholder:font-mono placeholder:text-ink-tertiary"
        />
      </div>

      <div>
        <label class="block text-xs font-medium text-ink-secondary mb-1">
          API Key
        </label>
        <div class="relative">
          <input
            :type="showKey ? 'text' : 'password'"
            v-model="form.apiKey"
            :placeholder="mode === 'edit' ? '•••••• (blank = keep current)' : 'sk-...'"
            autocomplete="off"
            class="w-full rounded border border-border bg-surface pl-2.5 pr-12 py-1.5 font-mono text-xs text-ink-primary placeholder:font-mono placeholder:text-ink-tertiary"
          />
          <button
            type="button"
            @click="showKey = !showKey"
            class="absolute right-2 top-1/2 -translate-y-1/2 font-mono text-xs text-ink-tertiary hover:text-ink-primary"
          >
            {{ showKey ? "hide" : "show" }}
          </button>
        </div>
      </div>

      <div>
        <div class="flex items-center justify-between mb-1">
          <label class="block text-xs font-medium text-ink-secondary">
            Model Name
          </label>
          <button
            type="button"
            @click="loadModels"
            :disabled="modelsLoading"
            class="font-mono text-[10px] text-ink-tertiary hover:text-ink-primary disabled:opacity-50"
          >
            {{ modelsLoading ? "loading…" : "⟳ load models" }}
          </button>
        </div>

        <select
          v-if="models.length > 0"
          :value="customModel ? CUSTOM_MODEL_VALUE : form.model"
          @change="onModelSelect"
          class="w-full rounded border border-border bg-surface px-2.5 py-1.5 font-mono text-xs text-ink-primary"
        >
          <option
            v-if="form.model && !models.includes(form.model)"
            :value="form.model"
          >
            {{ form.model }}
          </option>
          <option v-for="m in models" :key="m" :value="m">{{ m }}</option>
          <option :value="CUSTOM_MODEL_VALUE">Custom…</option>
        </select>

        <input
          v-if="models.length === 0 || customModel"
          v-model="form.model"
          type="text"
          placeholder="deepseek-chat"
          class="w-full rounded border border-border bg-surface px-2.5 py-1.5 font-mono text-xs text-ink-primary placeholder:font-mono placeholder:text-ink-tertiary"
        />

        <p v-if="modelsLoading" class="text-[10px] text-ink-tertiary mt-1">
          Fetching models from the provider…
        </p>
        <p v-else-if="modelsError" class="text-[10px] text-red-400 mt-1">
          {{ modelsError }}
        </p>
        <p
          v-else-if="models.length > 0"
          class="text-[10px] text-ink-tertiary mt-1"
        >
          {{ models.length }} models available on this endpoint.
        </p>
      </div>

      <label
        v-if="mode === 'create'"
        class="flex items-center gap-2 text-xs text-ink-secondary"
      >
        <input v-model="form.isDefault" type="checkbox" class="rounded border-border bg-surface text-accent" />
        Use as default credential
      </label>

      <div class="flex gap-2 pt-0.5">
        <button
          type="submit"
          :disabled="busy"
          class="flex-1 px-3 py-1.5 rounded-md bg-ink-primary hover:bg-ink-secondary text-xs font-medium text-base disabled:opacity-50 transition-colors"
        >
          {{ busy ? "Saving..." : "Save" }}
        </button>
        <button
          type="button"
          @click="cancelForm"
          :disabled="busy"
          class="px-3 py-1.5 rounded-md border border-border bg-transparent text-xs font-medium text-ink-secondary hover:text-ink-primary disabled:opacity-50"
        >
          Cancel
        </button>
      </div>
    </form>
  </section>
</template>
