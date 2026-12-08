import { useEffect, useState } from "react";
import { cancelOrder, fetchMyOrders, Order, payOrder, resendTicketEmail } from "../services/api";
import { AuthSession } from "../services/cognito";
import { QrCode } from "./QrCode";

interface MyOrdersProps {
  session: AuthSession;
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

export function MyOrders({ session }: MyOrdersProps) {
  const [orders, setOrders] = useState<Order[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [nowSec, setNowSec] = useState(() => Math.floor(Date.now() / 1000));

  async function loadOrders() {
    try {
      const data = await fetchMyOrders(session.idToken);
      setOrders(data.orders);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Gagal memuat daftar pesanan");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    loadOrders();
    const tick = window.setInterval(() => setNowSec(Math.floor(Date.now() / 1000)), 1000);
    return () => window.clearInterval(tick);
  }, [session.idToken]);

  async function handlePay(orderId: string) {
    setBusyId(orderId);
    setError(null);
    setNotice(null);
    try {
      const res = await payOrder(session.idToken, orderId);
      if (res.emailSent) {
        setNotice(`Pesanan ${orderId} lunas. E-Ticket & QR Code terkirim ke email via Amazon SES.`);
      } else if (res.emailWarning) {
        setNotice(`Pesanan ${orderId} lunas. Catatan email: ${res.emailWarning}`);
      } else {
        setNotice(`Pesanan ${orderId} berhasil dibayar.`);
      }
      await loadOrders();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Gagal memproses pembayaran");
    } finally {
      setBusyId(null);
    }
  }

  async function handleResendEmail(orderId: string) {
    setBusyId(orderId);
    setError(null);
    setNotice(null);
    try {
      const res = await resendTicketEmail(session.idToken, orderId);
      if (res.emailSent) {
        setNotice(`E-Ticket & QR Code untuk ${orderId} berhasil dikirim ulang ke email.`);
      } else if (res.emailWarning) {
        setNotice(`Gagal mengirim ulang email untuk ${orderId}: ${res.emailWarning}`);
      } else {
        setNotice(`Permintaan kirim ulang email untuk ${orderId} selesai diproses.`);
      }
      await loadOrders();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Gagal mengirim ulang e-ticket");
    } finally {
      setBusyId(null);
    }
  }

  async function handleCancel(orderId: string) {
    setBusyId(orderId);
    setError(null);
    setNotice(null);
    try {
      await cancelOrder(session.idToken, orderId);
      await loadOrders();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Gagal membatalkan pesanan");
    } finally {
      setBusyId(null);
    }
  }

  if (loading) return <p className="muted">Memuat tiket Anda...</p>;

  return (
    <section>
      <div className="row" style={{ marginBottom: "1rem" }}>
        <h2 style={{ margin: 0 }}>Tiket Saya</h2>
        <button type="button" className="btn" onClick={loadOrders}>
          Muat Ulang
        </button>
      </div>

      {notice && (
        <div className="alert" role="status">
          {notice}
        </div>
      )}

      {error && (
        <div className="alert alert-error" role="alert">
          {error}
        </div>
      )}

      {orders.length === 0 ? (
        <p className="muted">Belum ada riwayat pemesanan.</p>
      ) : (
        <div className="grid">
          {orders.map((order) => (
            <article key={order.orderId} className="card">
              <div className="row">
                <strong>{order.orderId}</strong>
                <span className={`badge badge-${order.status.toLowerCase()}`}>{order.status}</span>
              </div>
              <div className="muted">
                Event: {order.eventId} &middot; Kategori: {order.categoryId}
              </div>
              <div>
                {order.quantity} tiket &middot;{" "}
                <strong>{idrFormatter.format(order.totalAmount)}</strong>
              </div>

              {order.status === "CONFIRMED" && (
                <>
                  <div className="muted">
                    Batas bayar:{" "}
                    <span className="countdown">{formatRemaining(order.expiresAt, nowSec)}</span>
                  </div>
                  <div className="nav">
                    <button
                      type="button"
                      className="btn btn-primary"
                      disabled={busyId === order.orderId}
                      onClick={() => handlePay(order.orderId)}
                    >
                      {busyId === order.orderId ? "Memproses..." : "Bayar Sekarang (Simulasi)"}
                    </button>
                    <button
                      type="button"
                      className="btn btn-danger"
                      disabled={busyId === order.orderId}
                      onClick={() => handleCancel(order.orderId)}
                    >
                      Batalkan
                    </button>
                  </div>
                </>
              )}

              {order.status === "PAID" && order.ticketCode && (
                <div style={{ display: "flex", flexDirection: "column", gap: "0.5rem" }}>
                  <div className="alert" style={{ marginBottom: 0 }}>
                    Kode E-Ticket: <code>{order.ticketCode}</code>
                  </div>
                  <QrCode
                    value={JSON.stringify({
                      ticketCode: order.ticketCode,
                      orderId: order.orderId,
                      eventId: order.eventId,
                    })}
                    size={150}
                    label={`QR E-Ticket ${order.ticketCode}`}
                  />
                  {order.emailSentAt && (
                    <div className="muted" style={{ fontSize: "0.85rem" }}>
                      E-Ticket terakhir dikirim ke email:{" "}
                      {new Date(order.emailSentAt).toLocaleString("id-ID")}
                    </div>
                  )}
                  <div className="nav">
                    <button
                      type="button"
                      className="btn"
                      disabled={busyId === order.orderId}
                      onClick={() => handleResendEmail(order.orderId)}
                    >
                      {busyId === order.orderId ? "Mengirim..." : "Kirim Ulang E-Ticket"}
                    </button>
                  </div>
                </div>
              )}
            </article>
          ))}
        </div>
      )}
    </section>
  );
}
