import type {
  ChatStreamBody,
  ClearMessagesResponse,
  Credential,
  CredentialInput,
  DocumentItem,
  ListMessagesResponse,
  Project,
  SseEvent,
} from "../types/api";

async function parseJsonResponse<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const errBody = (await res.json()) as { detail?: string };
      if (errBody?.detail) {
        detail = errBody.detail;
      }
    } catch {
      // keep HTTP status fallback
    }
    throw new Error(detail);
  }
  return (await res.json()) as T;
}

export async function listProjects(): Promise<Project[]> {
  const res = await fetch("/api/projects");
  const data = await parseJsonResponse<{ projects: Project[] }>(res);
  return data.projects;
}

export async function createProject(
  name: string,
  description?: string
): Promise<Project> {
  const res = await fetch("/api/projects", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name, description: description || null }),
  });
  const data = await parseJsonResponse<{ project: Project }>(res);
  return data.project;
}

export async function deleteProject(projectId: string): Promise<void> {
  const res = await fetch(`/api/projects/${encodeURIComponent(projectId)}`, {
    method: "DELETE",
  });
  await parseJsonResponse<{ ok: boolean }>(res);
}

export async function listDocuments(projectId: string): Promise<DocumentItem[]> {
  const res = await fetch(
    `/api/projects/${encodeURIComponent(projectId)}/documents`
  );
  const data = await parseJsonResponse<{ documents: DocumentItem[] }>(res);
  return data.documents;
}

export async function uploadDocuments(
  projectId: string,
  files: File[]
): Promise<DocumentItem[]> {
  const formData = new FormData();
  for (const file of files) {
    formData.append("files", file);
  }
  const res = await fetch(
    `/api/projects/${encodeURIComponent(projectId)}/documents`,
    {
      method: "POST",
      body: formData,
    }
  );
  const data = await parseJsonResponse<{ documents: DocumentItem[] }>(res);
  return data.documents.map((doc) => ({
    ...doc,
    id: doc.id || doc.document_id || "",
  }));
}

export async function deleteDocument(
  projectId: string,
  docId: string
): Promise<void> {
  const res = await fetch(
    `/api/projects/${encodeURIComponent(projectId)}/documents/${encodeURIComponent(docId)}`,
    { method: "DELETE" }
  );
  await parseJsonResponse<{ ok: boolean }>(res);
}

export async function listMessages(
  projectId: string,
  opts?: { limit?: number; before?: string }
): Promise<ListMessagesResponse> {
  const params = new URLSearchParams();
  if (opts?.limit !== undefined) {
    params.set("limit", String(opts.limit));
  }
  if (opts?.before) {
    params.set("before", opts.before);
  }
  const qs = params.toString();
  const url = `/api/projects/${encodeURIComponent(projectId)}/messages${
    qs ? `?${qs}` : ""
  }`;
  const res = await fetch(url);
  return parseJsonResponse<ListMessagesResponse>(res);
}

export async function clearMessages(
  projectId: string
): Promise<ClearMessagesResponse> {
  const res = await fetch(
    `/api/projects/${encodeURIComponent(projectId)}/messages`,
    { method: "DELETE" }
  );
  return parseJsonResponse<ClearMessagesResponse>(res);
}

// --- Credentials (server-side provider profiles) ---

interface CredentialsResponse {
  credentials: Credential[];
}

export async function listCredentials(): Promise<Credential[]> {
  const res = await fetch("/api/credentials");
  const data = await parseJsonResponse<CredentialsResponse>(res);
  return data.credentials;
}

export async function createCredential(
  input: CredentialInput
): Promise<Credential[]> {
  const res = await fetch("/api/credentials", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });
  const data = await parseJsonResponse<CredentialsResponse>(res);
  return data.credentials;
}

export async function updateCredential(
  credentialId: string,
  input: Partial<CredentialInput>
): Promise<Credential[]> {
  const res = await fetch(
    `/api/credentials/${encodeURIComponent(credentialId)}`,
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
    }
  );
  const data = await parseJsonResponse<CredentialsResponse>(res);
  return data.credentials;
}

export async function deleteCredential(
  credentialId: string
): Promise<Credential[]> {
  const res = await fetch(
    `/api/credentials/${encodeURIComponent(credentialId)}`,
    { method: "DELETE" }
  );
  const data = await parseJsonResponse<CredentialsResponse>(res);
  return data.credentials;
}

export async function setDefaultCredential(
  credentialId: string
): Promise<Credential[]> {
  const res = await fetch(
    `/api/credentials/${encodeURIComponent(credentialId)}/default`,
    { method: "POST" }
  );
  const data = await parseJsonResponse<CredentialsResponse>(res);
  return data.credentials;
}

/** Model catalogue for a saved credential (uses its stored key + base URL). */
export async function fetchCredentialModels(
  credentialId: string
): Promise<string[]> {
  const res = await fetch(
    `/api/credentials/${encodeURIComponent(credentialId)}/models`
  );
  const data = await parseJsonResponse<{ models: string[] }>(res);
  return data.models;
}

/** Model catalogue for an unsaved base URL + API key (form preview). */
export async function previewModels(input: {
  baseUrl: string;
  apiKey: string;
}): Promise<string[]> {
  const res = await fetch("/api/credentials/models/preview", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ base_url: input.baseUrl, api_key: input.apiKey }),
  });
  const data = await parseJsonResponse<{ models: string[] }>(res);
  return data.models;
}

export interface ChatStreamHandle extends AsyncIterable<SseEvent> {
  controller: AbortController;
  abort: () => void;
  done: Promise<void>;
}

function extractEventsFromBlock(rawBlock: string): SseEvent[] {
  const lines = rawBlock.split("\n");
  const dataLines: string[] = [];
  for (const line of lines) {
    if (line.startsWith("data:")) {
      dataLines.push(line.slice(5).trimStart());
    }
  }
  if (dataLines.length === 0) {
    return [];
  }
  const jsonPayload = dataLines.join("\n").trim();
  if (!jsonPayload) {
    return [];
  }
  return [JSON.parse(jsonPayload) as SseEvent];
}

export interface ChatStreamOptions {
  /** One-off overrides sent as headers; they win over saved credentials. */
  overrideApiKey?: string;
  overrideBaseUrl?: string;
  overrideModel?: string;
}

export function streamChat(
  projectId: string,
  body: ChatStreamBody,
  onEvent?: (event: SseEvent) => void,
  options?: ChatStreamOptions
): ChatStreamHandle {
  const controller = new AbortController();
  const queue: SseEvent[] = [];
  let notifyQueue: (() => void) | null = null;
  let streamEnded = false;
  let streamError: unknown = null;

  const pushEvent = (event: SseEvent) => {
    onEvent?.(event);
    queue.push(event);
    if (notifyQueue) {
      const wake = notifyQueue;
      notifyQueue = null;
      wake();
    }
  };

  const finishQueue = (err?: unknown) => {
    if (err !== undefined) {
      streamError = err;
    }
    streamEnded = true;
    if (notifyQueue) {
      const wake = notifyQueue;
      notifyQueue = null;
      wake();
    }
  };

  const done = (async () => {
    try {
      const headers: Record<string, string> = {
        "Content-Type": "application/json",
      };
      if (options?.overrideApiKey?.trim()) {
        headers["X-API-Key"] = options.overrideApiKey.trim();
      }
      if (options?.overrideBaseUrl?.trim()) {
        headers["X-Base-URL"] = options.overrideBaseUrl.trim();
      }
      if (options?.overrideModel?.trim()) {
        headers["X-Model-Name"] = options.overrideModel.trim();
      }

      const res = await fetch(
        `/api/projects/${encodeURIComponent(projectId)}/chat/stream`,
        {
          method: "POST",
          headers,
          body: JSON.stringify(body),
          signal: controller.signal,
        }
      );

      if (!res.ok) {
        let msg = `Request failed (${res.status})`;
        try {
          const data = (await res.json()) as { detail?: string };
          if (data?.detail) {
            msg = data.detail;
          }
        } catch {
          // ignore
        }
        pushEvent({ type: "error", message: msg });
        finishQueue();
        return;
      }

      if (!res.body) {
        pushEvent({ type: "error", message: "Empty response stream from server." });
        finishQueue();
        return;
      }

      const reader = res.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buffer = "";

      while (true) {
        const { value, done: readerDone } = await reader.read();
        if (readerDone) {
          break;
        }
        buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");

        let boundaryIdx = buffer.indexOf("\n\n");
        while (boundaryIdx !== -1) {
          const block = buffer.slice(0, boundaryIdx);
          buffer = buffer.slice(boundaryIdx + 2);
          for (const ev of extractEventsFromBlock(block)) {
            pushEvent(ev);
          }
          boundaryIdx = buffer.indexOf("\n\n");
        }
      }

      buffer += decoder.decode().replace(/\r\n/g, "\n");
      if (buffer.trim()) {
        for (const ev of extractEventsFromBlock(buffer)) {
          pushEvent(ev);
        }
      }

      finishQueue();
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") {
        finishQueue();
        return;
      }
      const message =
        err instanceof Error ? err.message : "Network error during streaming.";
      pushEvent({ type: "error", message });
      finishQueue(err);
    }
  })();

  return {
    controller,
    abort: () => controller.abort(),
    done,
    async *[Symbol.asyncIterator]() {
      while (true) {
        if (queue.length > 0) {
          const next = queue.shift()!;
          yield next;
          continue;
        }
        if (streamEnded) {
          if (streamError) {
            throw streamError;
          }
          return;
        }
        await new Promise<void>((resolve) => {
          notifyQueue = resolve;
        });
      }
    },
  };
}
