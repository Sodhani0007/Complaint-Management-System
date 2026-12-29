import axios from "axios";
import type {
  ComplaintCreatePayload,
  ComplaintListQuery,
  ComplaintRead,
  ComplaintSummary,
  ComplaintTransitionPayload,
  CompletenessCheckResult,
  DuplicateCheckResult,
  ExtractionResponse,
  RiskAssessmentResult,
  SummaryResult,
} from "../types/complaint";

const client = axios.create({
  baseURL: import.meta.env.VITE_API_BASE_URL || "/api/v1",
  timeout: 180000, // Allows a sleeping free-tier server to start; UI explains the wait.
});

let sessionToken: string | null = null;
export function setSessionToken(token: string | null) { sessionToken = token; }
client.interceptors.request.use((config) => {
  if (sessionToken) config.headers.Authorization = `Bearer ${sessionToken}`;
  return config;
});
client.interceptors.response.use((response) => response, (error) => {
  if (error.response?.status === 401 && sessionToken) {
    sessionToken = null;
    window.dispatchEvent(new Event("session-expired"));
  }
  return Promise.reject(error);
});

export interface Session { access_token: string; role: string; expires_in: number }
export async function getAuthConfig() {
  return (await client.get<{ demo_enabled: boolean; live_ai_enabled: boolean }>("/auth/config")).data;
}
export async function login(email: string, password: string) {
  return (await client.post<Session>("/auth/login", { email, password })).data;
}
export async function enterDemo() {
  return (await client.post<Session>("/auth/demo")).data;
}
export async function logout() { await client.post("/auth/logout"); }
export interface ComplaintListResult { items: ComplaintRead[]; total: number }
export async function listComplaints(query: ComplaintListQuery = {}): Promise<ComplaintListResult> {
  const params: Record<string, string | number> = {
    page: query.page ?? 1,
    page_size: query.page_size ?? 10,
    sort: query.sort ?? "newest",
  };
  if (query.q && query.q.trim()) params.q = query.q.trim();
  if (query.severity) params.severity = query.severity;
  if (query.priority) params.priority = query.priority;
  if (query.status) params.status = query.status;
  const response = await client.get<ComplaintRead[]>("/complaints", { params });
  const headerTotal = Number(response.headers["x-total-count"]);
  const total = Number.isFinite(headerTotal) ? headerTotal : response.data.length;
  return { items: response.data, total };
}
export async function getComplaintSummary(): Promise<ComplaintSummary> {
  return (await client.get<ComplaintSummary>("/complaints/summary")).data;
}
export async function transitionComplaint(
  id: number,
  payload: ComplaintTransitionPayload
): Promise<ComplaintRead> {
  return (await client.post<ComplaintRead>(`/complaints/${id}/transitions`, payload)).data;
}

export async function extractFromFile(file: File): Promise<ExtractionResponse> {
  const formData = new FormData();
  formData.append("file", file);
  const { data } = await client.post<ExtractionResponse>("/complaints/extract", formData, {
    headers: { "Content-Type": "multipart/form-data" },
  });
  return data;
}

export async function extractFromText(text: string): Promise<ExtractionResponse> {
  const formData = new FormData();
  formData.append("text", text);
  const { data } = await client.post<ExtractionResponse>("/complaints/extract", formData);
  return data;
}

export async function saveComplaint(
  payload: ComplaintCreatePayload,
  idempotencyKey?: string | null
): Promise<ComplaintRead> {
  const headers = idempotencyKey ? { "Idempotency-Key": idempotencyKey } : undefined;
  const { data } = await client.post<ComplaintRead>("/complaints", payload, { headers });
  return data;
}

export async function getComplaint(id: number): Promise<ComplaintRead> {
  const { data } = await client.get<ComplaintRead>(`/complaints/${id}`);
  return data;
}

// --- Bonus AI features — all operate on an already-saved complaint ---

export async function checkCompleteness(complaintId: number): Promise<CompletenessCheckResult> {
  const { data } = await client.post<CompletenessCheckResult>(`/complaints/${complaintId}/completeness-check`);
  return data;
}

export async function generateSummary(complaintId: number): Promise<SummaryResult> {
  const { data } = await client.post<SummaryResult>(`/complaints/${complaintId}/summary`);
  return data;
}

export async function checkDuplicates(complaintId: number): Promise<DuplicateCheckResult> {
  const { data } = await client.post<DuplicateCheckResult>(`/complaints/${complaintId}/duplicate-check`);
  return data;
}

export async function getRiskAssessment(complaintId: number): Promise<RiskAssessmentResult> {
  const { data } = await client.post<RiskAssessmentResult>(`/complaints/${complaintId}/risk-assessment`);
  return data;
}

/** Normalizes axios errors into a plain message string — components and
 * Redux slices should never need to know axios's error shape directly. */
export function extractErrorMessage(error: unknown): string {
  if (axios.isAxiosError(error)) {
    const detail = error.response?.data?.detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) return detail.map((item) => `${item.loc?.slice(1).join(".")}: ${item.msg}`).join("; ");
    return error.message || "Request failed";
  }
  return error instanceof Error ? error.message : "Unknown error";
}
