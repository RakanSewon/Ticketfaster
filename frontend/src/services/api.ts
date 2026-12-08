import { APP_CONFIG } from "../config";

export interface ConcertEvent {
  eventId: string;
  title: string;
  artist: string;
  venue: string;
  eventDate: string;
  saleStartTime: string;
  status: "UPCOMING" | "ON_SALE" | "ENDED";
}

export interface TicketCategory {
  eventId: string;
  categoryId: string;
  name: string;
  price: number;
  totalQuota: number;
  availableQuota: number;
}

export interface Order {
  orderId: string;
  userId: string;
  userEmail?: string;
  eventId: string;
  categoryId: string;
  quantity: number;
  totalAmount: number;
  status: "PENDING" | "CONFIRMED" | "FAILED_SOLD_OUT" | "PAID" | "CANCELLED" | "EXPIRED";
  expiresAt?: number;
  ticketCode?: string;
  paidAt?: string;
  emailSentAt?: string;
  createdAt: string;
}

async function apiFetch<T>(
  path: string,
  options: RequestInit = {},
  idToken?: string
): Promise<T> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(options.headers as Record<string, string> | undefined),
  };
  if (idToken) {
    headers.Authorization = `Bearer ${idToken}`;
  }

  const res = await fetch(`${APP_CONFIG.apiEndpoint}${path}`, {
    ...options,
    headers,
  });

  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.message || `Request failed (${res.status})`);
  }
  return data as T;
}

export function fetchEvents(): Promise<{ events: ConcertEvent[] }> {
  return apiFetch("/events");
}

export function fetchEventDetail(
  eventId: string
): Promise<{ event: ConcertEvent; categories: TicketCategory[] }> {
  return apiFetch(`/events/${encodeURIComponent(eventId)}`);
}

export function createOrder(
  idToken: string,
  payload: { eventId: string; categoryId: string; quantity: number },
  idempotencyKey: string
): Promise<{ order: Order }> {
  return apiFetch(
    "/orders",
    {
      method: "POST",
      headers: { "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(payload),
    },
    idToken
  );
}

export function fetchOrder(idToken: string, orderId: string): Promise<{ order: Order }> {
  return apiFetch(`/orders/${encodeURIComponent(orderId)}`, {}, idToken);
}

export interface PayOrderResponse {
  order: Order;
  emailSent: boolean;
  emailWarning?: string;
}

export function payOrder(idToken: string, orderId: string): Promise<PayOrderResponse> {
  return apiFetch(`/orders/${encodeURIComponent(orderId)}/pay`, { method: "POST" }, idToken);
}

export function resendTicketEmail(idToken: string, orderId: string): Promise<PayOrderResponse> {
  return apiFetch(
    `/orders/${encodeURIComponent(orderId)}/resend-email`,
    { method: "POST" },
    idToken
  );
}

export function cancelOrder(idToken: string, orderId: string): Promise<{ order: Order }> {
  return apiFetch(`/orders/${encodeURIComponent(orderId)}/cancel`, { method: "POST" }, idToken);
}

export function fetchMyOrders(idToken: string): Promise<{ orders: Order[] }> {
  return apiFetch("/users/me/orders", {}, idToken);
}

export interface AdminCategoryInput {
  categoryId?: string;
  name: string;
  price: number;
  totalQuota: number;
}

export interface CreateAdminEventPayload {
  eventId?: string;
  title: string;
  artist: string;
  venue: string;
  eventDate: string;
  saleStartTime: string;
  status: "UPCOMING" | "ON_SALE" | "ENDED";
  categories: AdminCategoryInput[];
}

export interface UpdateAdminEventPayload {
  title?: string;
  artist?: string;
  venue?: string;
  eventDate?: string;
  saleStartTime?: string;
  status?: "UPCOMING" | "ON_SALE" | "ENDED";
}

export function createAdminEvent(
  idToken: string,
  payload: CreateAdminEventPayload
): Promise<{ event: ConcertEvent; categories: TicketCategory[] }> {
  return apiFetch(
    "/admin/events",
    {
      method: "POST",
      body: JSON.stringify(payload),
    },
    idToken
  );
}

export function updateAdminEvent(
  idToken: string,
  eventId: string,
  payload: UpdateAdminEventPayload
): Promise<{ event: ConcertEvent }> {
  return apiFetch(
    `/admin/events/${encodeURIComponent(eventId)}`,
    {
      method: "PUT",
      body: JSON.stringify(payload),
    },
    idToken
  );
}
