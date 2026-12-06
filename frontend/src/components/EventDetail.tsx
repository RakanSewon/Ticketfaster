import { useEffect, useState } from "react";
import {
  cancelOrder,
  ConcertEvent,
  createOrder,
  fetchEventDetail,
  fetchOrder,
  Order,
  payOrder,
  TicketCategory,
} from "../services/api";
import { AuthSession } from "../services/cognito";
import { QrCode } from "./QrCode";

interface EventDetailProps {
  eventId: string;
  session: AuthSession | null;
  onBack: () => void;
  onRequireAuth: () => void;
  onGoToOrders: () => void;
}

const idrFormatter = new Intl.NumberFormat("id-ID", {
  style: "currency",
  currency: "IDR",
  maximumFractionDigits: 0,
});

function formatRemaining(expiresAt?: number, nowSec?: number): string {
  if (!expiresAt || !nowSec) return "--:--";
  const diff = Math.max(0, expiresAt - nowSec);
  const mins = Math.floor(diff / 60);
  const secs = diff % 60;
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

export function EventDetail({
  eventId,
  session,
  onBack,
  onRequireAuth,
  onGoToOrders,
}: EventDetailProps) {
  const [concert, setConcert] = useState<ConcertEvent | null>(null);
  const [categories, setCategories] = useState<TicketCategory[]>([]);
  const [quantities, setQuantities] = useState<Record<string, number>>({});
  const [activeOrder, setActiveOrder] = useState<Order | null>(null);
  const [payNotice, setPayNotice] = useState<string | null>(null);
  const [paying, setPaying] = useState(false);
  const [loading, setLoading] = useState(true);
  const [submittingCat, setSubmittingCat] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [nowSec, setNowSec] = useState(() => Math.floor(Date.now() / 1000));

  // Short-poll event quota every 4 seconds for real-time availability
  useEffect(() => {
    let active = true;
    async function load() {
      try {
        const data = await fetchEventDetail(eventId);
        if (!active) return;
        setConcert(data.event);
        setCategories(data.categories);
        setError(null);
      } catch (err) {
        if (active) setError(err instanceof Error ? err.message : "Gagal memuat detail konser");
      } finally {
        if (active) setLoading(false);
      }
    }

    load();
    const timer = window.setInterval(load, 4000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [eventId]);

  // Poll order status every 2 seconds while PENDING in SQS queue
  useEffect(() => {
    if (!session || !activeOrder || activeOrder.status !== "PENDING") return;
    let active = true;

    const timer = window.setInterval(async () => {
      try {
        const data = await fetchOrder(session.idToken, activeOrder.orderId);
        if (active) setActiveOrder(data.order);
      } catch {
        // Keep polling on transient error
      }
    }, 2000);

    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [session, activeOrder]);

  // Live 1-second tick for 15-minute payment countdown
  useEffect(() => {
    if (!activeOrder || activeOrder.status !== "CONFIRMED") return;
    const timer = window.setInterval(() => setNowSec(Math.floor(Date.now() / 1000)), 1000);
    return () => window.clearInterval(timer);
  }, [activeOrder]);

  async function handleOrder(categoryId: string) {
    if (!session) {
      onRequireAuth();
      return;
    }

    const quantity = quantities[categoryId] ?? 1;
    setSubmittingCat(categoryId);
    setError(null);

    try {
      const idempotencyKey = crypto.randomUUID();
      const { order } = await createOrder(
        session.idToken,
        { eventId, categoryId, quantity },
        idempotencyKey
      );
      setActiveOrder(order);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Gagal membuat pesanan");
    } finally {
      setSubmittingCat(null);
    }
  }

  async function handlePayActive() {
    if (!session || !activeOrder) return;
    setPaying(true);
    setError(null);
    setPayNotice(null);
    try {
      const res = await payOrder(session.idToken, activeOrder.orderId);
      setActiveOrder(res.order);
      if (res.emailSent) {
        setPayNotice("E-Ticket berhasil dikirim ke email Anda melalui Amazon SES.");
      } else if (res.emailWarning) {
        setPayNotice(`Pembayaran berhasil. Catatan email: ${res.emailWarning}`);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Gagal memproses pembayaran");
    } finally {
      setPaying(false);
    }
  }

  async function handleCancelActive() {
    if (!session || !activeOrder) return;
    setError(null);
    try {
      const { order } = await cancelOrder(session.idToken, activeOrder.orderId);
      setActiveOrder(order);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Gagal membatalkan pesanan");
    }
  }

  if (loading) return <p className="muted">Memuat detail konser...</p>;
  if (!concert) return <p className="alert alert-error">Konser tidak ditemukan.</p>;

  return (
    <section>
      <button type="button" className="btn" onClick={onBack} style={{ marginBottom: "1rem" }}>
        &larr; Kembali ke Daftar Konser
      </button>

      <div className="card" style={{ marginBottom: "1.25rem" }}>
        <div className="row">
          <h2 style={{ margin: 0 }}>{concert.title}</h2>
          <span className={`badge badge-${concert.status.toLowerCase()}`}>{concert.status}</span>
        </div>
        <p className="muted" style={{ margin: 0 }}>
          {concert.artist} &middot; {concert.venue}
        </p>
        <p className="muted" style={{ margin: 0 }}>
          Tanggal Konser: {new Date(concert.eventDate).toLocaleString("id-ID")} | Mulai Penjualan:{" "}
          {new Date(concert.saleStartTime).toLocaleString("id-ID")}
        </p>
      </div>

      {error && (
        <div className="alert alert-error" role="alert">
          {error}
        </div>
      )}

      {activeOrder && (
        <div className="card" style={{ marginBottom: "1.25rem" }} aria-live="polite">
          <div className="row">
            <strong>Pesanan {activeOrder.orderId}</strong>
            <span className={`badge badge-${activeOrder.status.toLowerCase()}`}>
              {activeOrder.status}
            </span>
          </div>
          {activeOrder.status === "PENDING" && (
            <p className="muted" style={{ margin: 0 }}>
              Pesanan sedang diproses dalam antrean SQS... Halaman akan diperbarui otomatis.
            </p>
          )}
          {activeOrder.status === "CONFIRMED" && (
            <>
              <p style={{ margin: 0 }}>
                Tiket berhasil diamankan! Total:{" "}
                <strong>{idrFormatter.format(activeOrder.totalAmount)}</strong>. Sisa waktu bayar:{" "}
                <span className="countdown">{formatRemaining(activeOrder.expiresAt, nowSec)}</span>
              </p>
              <div className="nav">
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={paying}
                  onClick={handlePayActive}
                >
                  {paying ? "Memproses Pembayaran..." : "Bayar Sekarang (Simulasi)"}
                </button>
                <button type="button" className="btn" onClick={onGoToOrders}>
                  Lihat di Tiket Saya
                </button>
                <button type="button" className="btn btn-danger" onClick={handleCancelActive}>
                  Batalkan Pesanan
                </button>
              </div>
            </>
          )}
          {activeOrder.status === "PAID" && activeOrder.ticketCode && (
            <>
              <p style={{ margin: 0 }}>
                Pembayaran selesai! Kode E-Ticket: <code>{activeOrder.ticketCode}</code>
              </p>
              {payNotice && <p className="muted" style={{ margin: 0 }}>{payNotice}</p>}
              <QrCode
                value={JSON.stringify({
                  ticketCode: activeOrder.ticketCode,
                  orderId: activeOrder.orderId,
                  eventId: activeOrder.eventId,
                })}
                label={`QR E-Ticket ${activeOrder.ticketCode}`}
              />
            </>
          )}
          {activeOrder.status === "FAILED_SOLD_OUT" && (
            <p className="muted" style={{ margin: 0 }}>
              Maaf, kuota tiket untuk kategori yang dipilih sudah habis saat diproses.
            </p>
          )}
        </div>
      )}

      <h3>Kategori Tiket (Auto-refresh tiap 4 detik)</h3>
      <div className="grid">
        {categories.map((cat) => {
          const soldOut = cat.availableQuota <= 0;
          const canBuy = concert.status === "ON_SALE" && !soldOut;
          const qty = quantities[cat.categoryId] ?? 1;

          return (
            <article key={cat.categoryId} className="card">
              <div className="row">
                <strong>{cat.name}</strong>
                {soldOut ? (
                  <span className="badge badge-failed_sold_out">SOLD OUT</span>
                ) : (
                  <span className="muted">
                    Sisa {cat.availableQuota} / {cat.totalQuota}
                  </span>
                )}
              </div>
              <div style={{ fontSize: "1.1rem", fontWeight: 700 }}>
                {idrFormatter.format(cat.price)}
              </div>

              <div className="row">
                <label htmlFor={`qty-${cat.categoryId}`} className="muted">
                  Jumlah (maks. 4)
                </label>
                <select
                  id={`qty-${cat.categoryId}`}
                  value={qty}
                  disabled={!canBuy}
                  onChange={(e) =>
                    setQuantities((prev) => ({
                      ...prev,
                      [cat.categoryId]: Number(e.target.value),
                    }))
                  }
                >
                  {[1, 2, 3, 4].map((n) => (
                    <option key={n} value={n} disabled={n > cat.availableQuota}>
                      {n} tiket
                    </option>
                  ))}
                </select>
              </div>

              <button
                type="button"
                className="btn btn-primary"
                disabled={!canBuy || submittingCat === cat.categoryId}
                onClick={() => handleOrder(cat.categoryId)}
              >
                {soldOut
                  ? "SOLD OUT"
                  : submittingCat === cat.categoryId
                    ? "Mengirim ke Antrean..."
                    : "Pesan Tiket"}
              </button>
            </article>
          );
        })}
      </div>
    </section>
  );
}
