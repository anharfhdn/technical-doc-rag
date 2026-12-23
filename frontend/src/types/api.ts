export interface Project {
  id: string;
  name: string;
  description: string | null;
  created_at: string;
}

export type DocumentStatus = "indexing" | "ready" | "failed";

export interface DocumentItem {
  id: string;
  document_id?: string;
  project_id?: string;
  filename: string;
  chunk_count: number;
  status: DocumentStatus;
  error: string | null;
  uploaded_at: string;
}

export type ProviderPreset = "openrouter" | "deepseek" | "openai" | "custom";

/** A provider profile stored server-side in SQLite (API key is masked). */
export interface Credential {
  id: string;
  name: string;
  preset: ProviderPreset;
  base_url: string | null;
  model: string;
  api_key_masked: string;
  is_default: boolean;
  created_at: string;
  updated_at: string;
}

/** Payload for creating/updating a credential (api_key "" on update = keep). */
export interface CredentialInput {
  name: string;
  preset: ProviderPreset;
  api_key: string;
  base_url: string;
  model: string;
  is_default?: boolean;
}

export interface StoredSource {
  source: string;
  page: number;
  snippet: string;
  parent_id: string;
}

export interface StoredMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  sources: StoredSource[] | null;
  model: string | null;
  created_at: string;
}

export interface ListMessagesResponse {
  messages: StoredMessage[];
}

export interface ClearMessagesResponse {
  deleted: number;
}

export interface ChatStreamBody {
  message: string;
  selected_filenames: string[] | null;
  credential_id?: string | null;
}

export type SseEvent =
  | {
      type: "meta";
      user_message_id?: string;
      assistant_message_id?: string;
      model?: string;
    }
  | { type: "status"; message: string }
  | { type: "sources"; sources: StoredSource[] }
  | { type: "token"; content: string }
  | { type: "done" }
  | { type: "error"; message: string };
