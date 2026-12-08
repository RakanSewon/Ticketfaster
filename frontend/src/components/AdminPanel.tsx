import { FormEvent, useState } from "react";
import {
  AdminCategoryInput,
  ConcertEvent,
  createAdminEvent,
  updateAdminEvent,
} from "../services/api";
import { AuthSession } from "../services/cognito";

interface AdminPanelProps {
  session: AuthSession;
  events: ConcertEvent[];
  onEventsChanged: () => Promise<void>;
}

interface CategoryDraft {
  categoryId: string;
  name: string;
  price: string;
  totalQuota: string;
}

const EMPTY_CATEGORY: CategoryDraft = {
  categoryId: "",
  name: "",
  price: "500000",
  totalQuota: "50",
};

function toLocalDatetimeInput(iso?: string): string {
  const date = iso ? new Date(iso) : new Date(Date.now() + 3600 * 1000);
  if (Number.isNaN(date.getTime())) return "";
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(
    date.getHours()
  )}:${pad(date.getMinutes())}`;
}

export function AdminPanel({ session, events, onEventsChanged }: AdminPanelProps) {
  const [eventId, setEventId] = useState("");
  const [title, setTitle] = useState("");
  const [artist, setArtist] = useState("");
  const [venue, setVenue] = useState("");
  const [eventDate, setEventDate] = useState(() =>
    toLocalDatetimeInput(new Date(Date.now() + 7 * 24 * 3600 * 1000).toISOString())
  );
  const [saleStartTime, setSaleStartTime] = useState(() =>
    toLocalDatetimeInput(new Date().toISOString())
  );
  const [status, setStatus] = useState<ConcertEvent["status"]>("ON_SALE");
  const [categories, setCategories] = useState<CategoryDraft[]>([
    { categoryId: "CAT-VIP", name: "VIP Seating", price: "2000000", totalQuota: "50" },
    { categoryId: "CAT-FEST", name: "Festival", price: "1000000", totalQuota: "150" },
  ]);

  const [submitting, setSubmitting] = useState(false);
  const [updatingId, setUpdatingId] = useState<string | null>(null);
  const [editingEvent, setEditingEvent] = useState<ConcertEvent | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  function updateCategory(index: number, field: keyof CategoryDraft, value: string) {
    setCategories((prev) =>
      prev.map((item, idx) => (idx === index ? { ...item, [field]: value } : item))
    );
  }

  function addCategory() {
    setCategories((prev) => [...prev, { ...EMPTY_CATEGORY }]);
  }

  function removeCategory(index: number) {
    setCategories((prev) => prev.filter((_, idx) => idx !== index));
  }

  async function handleCreateEvent(e: FormEvent) {
    e.preventDefault();
    setSubmitting(true);
    setError(null);
    setNotice(null);

    try {
      const normalizedCategories: AdminCategoryInput[] = categories.map((cat) => ({
        ...(cat.categoryId.trim() ? { categoryId: cat.categoryId.trim() } : {}),
        name: cat.name.trim(),
        price: Number(cat.price),
        totalQuota: Number(cat.totalQuota),
      }));

      const res = await createAdminEvent(session.idToken, {
        ...(eventId.trim() ? { eventId: eventId.trim() } : {}),
        title: title.trim(),
        artist: artist.trim(),
        venue: venue.trim(),
        eventDate: new Date(eventDate).toISOString(),
        saleStartTime: new Date(saleStartTime).toISOString(),
        status,
        categories: normalizedCategories,
      });

      setNotice(`Konser "${res.event.title}" (${res.event.eventId}) berhasil dibuat.`);
      setEventId("");
      setTitle("");
      setArtist("");
      setVenue("");
      await onEventsChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Gagal membuat konser");
    } finally {
      setSubmitting(false);
    }
  }

  async function handleQuickStatus(targetEventId: string, nextStatus: ConcertEvent["status"]) {
    setUpdatingId(targetEventId);
    setError(null);
    setNotice(null);

    try {
      await updateAdminEvent(session.idToken, targetEventId, { status: nextStatus });
      setNotice(`Status konser ${targetEventId} diubah menjadi ${nextStatus}.`);
      await onEventsChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Gagal mengubah status konser");
    } finally {
      setUpdatingId(null);
    }
  }

  async function handleSaveEdit(e: FormEvent) {
    e.preventDefault();
    if (!editingEvent) return;

    setUpdatingId(editingEvent.eventId);
    setError(null);
    setNotice(null);

    try {
      await updateAdminEvent(session.idToken, editingEvent.eventId, {
        title: editingEvent.title.trim(),
        artist: editingEvent.artist.trim(),
        venue: editingEvent.venue.trim(),
        eventDate: new Date(editingEvent.eventDate).toISOString(),
        saleStartTime: new Date(editingEvent.saleStartTime).toISOString(),
        status: editingEvent.status,
      });
      setNotice(`Konser ${editingEvent.eventId} berhasil diperbarui.`);
      setEditingEvent(null);
      await onEventsChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Gagal memperbarui konser");
    } finally {
      setUpdatingId(null);
    }
  }

  return (
    <section style={{ display: "flex", flexDirection: "column", gap: "1.5rem" }}>
      <div className="row">
        <h2 style={{ margin: 0 }}>Panel Admin Konser</h2>
        <span className="badge badge-on_sale">Grup: Admin</span>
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

      <form className="card" onSubmit={handleCreateEvent}>
        <h3 style={{ marginTop: 0 }}>Buat Konser Baru</h3>

        <div className="grid">
          <div className="field">
            <label htmlFor="admin-event-id">Event ID (opsional)</label>
            <input
              id="admin-event-id"
              type="text"
              placeholder="Kosongkan untuk auto-generate"
              value={eventId}
              onChange={(e) => setEventId(e.target.value)}
            />
          </div>

          <div className="field">
            <label htmlFor="admin-title">Nama Konser</label>
            <input
              id="admin-title"
              type="text"
              required
              placeholder="Contoh: Coldplay World Tour"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
            />
          </div>

          <div className="field">
            <label htmlFor="admin-artist">Artis / Penampil</label>
            <input
              id="admin-artist"
              type="text"
              required
              value={artist}
              onChange={(e) => setArtist(e.target.value)}
            />
          </div>

          <div className="field">
            <label htmlFor="admin-venue">Lokasi (Venue)</label>
            <input
              id="admin-venue"
              type="text"
              required
              value={venue}
              onChange={(e) => setVenue(e.target.value)}
            />
          </div>

          <div className="field">
            <label htmlFor="admin-event-date">Tanggal & Waktu Konser</label>
            <input
              id="admin-event-date"
              type="datetime-local"
              required
              value={eventDate}
              onChange={(e) => setEventDate(e.target.value)}
            />
          </div>

          <div className="field">
            <label htmlFor="admin-sale-start">Waktu Mulai Penjualan</label>
            <input
              id="admin-sale-start"
              type="datetime-local"
              required
              value={saleStartTime}
              onChange={(e) => setSaleStartTime(e.target.value)}
            />
          </div>

          <div className="field">
            <label htmlFor="admin-status">Status Awal</label>
            <select
              id="admin-status"
              value={status}
              onChange={(e) => setStatus(e.target.value as ConcertEvent["status"])}
            >
              <option value="UPCOMING">UPCOMING</option>
              <option value="ON_SALE">ON_SALE</option>
              <option value="ENDED">ENDED</option>
            </select>
          </div>
        </div>

        <div className="row" style={{ marginTop: "0.5rem" }}>
          <h4 style={{ margin: 0 }}>Kategori Tiket</h4>
          <button type="button" className="btn" onClick={addCategory}>
            + Tambah Kategori
          </button>
        </div>

        {categories.map((cat, idx) => (
          <div
            key={idx}
            className="grid"
            style={{
              padding: "0.75rem",
              borderRadius: "0.5rem",
              border: "1px solid var(--border)",
              alignItems: "end",
            }}
          >
            <div className="field" style={{ marginBottom: 0 }}>
              <label htmlFor={`cat-id-${idx}`}>Category ID (opsional)</label>
              <input
                id={`cat-id-${idx}`}
                type="text"
                placeholder="CAT-VIP"
                value={cat.categoryId}
                onChange={(e) => updateCategory(idx, "categoryId", e.target.value)}
              />
            </div>
            <div className="field" style={{ marginBottom: 0 }}>
              <label htmlFor={`cat-name-${idx}`}>Nama Kategori</label>
              <input
                id={`cat-name-${idx}`}
                type="text"
                required
                placeholder="VIP Seating"
                value={cat.name}
                onChange={(e) => updateCategory(idx, "name", e.target.value)}
              />
            </div>
            <div className="field" style={{ marginBottom: 0 }}>
              <label htmlFor={`cat-price-${idx}`}>Harga (IDR)</label>
              <input
                id={`cat-price-${idx}`}
                type="number"
                min={0}
                required
                value={cat.price}
                onChange={(e) => updateCategory(idx, "price", e.target.value)}
              />
            </div>
            <div className="field" style={{ marginBottom: 0 }}>
              <label htmlFor={`cat-quota-${idx}`}>Total Kuota</label>
              <input
                id={`cat-quota-${idx}`}
                type="number"
                min={1}
                required
                value={cat.totalQuota}
                onChange={(e) => updateCategory(idx, "totalQuota", e.target.value)}
              />
            </div>
            {categories.length > 1 && (
              <button
                type="button"
                className="btn btn-danger"
                onClick={() => removeCategory(idx)}
              >
                Hapus
              </button>
            )}
          </div>
        ))}

        <div>
          <button type="submit" className="btn btn-primary" disabled={submitting}>
            {submitting ? "Menyimpan..." : "Simpan Konser Baru"}
          </button>
        </div>
      </form>

      {editingEvent && (
        <form className="card" onSubmit={handleSaveEdit}>
          <div className="row">
            <h3 style={{ margin: 0 }}>Edit Konser: {editingEvent.eventId}</h3>
            <button type="button" className="btn" onClick={() => setEditingEvent(null)}>
              Tutup
            </button>
          </div>
          <div className="grid">
            <div className="field">
              <label htmlFor="edit-title">Nama Konser</label>
              <input
                id="edit-title"
                type="text"
                required
                value={editingEvent.title}
                onChange={(e) =>
                  setEditingEvent({ ...editingEvent, title: e.target.value })
                }
              />
            </div>
            <div className="field">
              <label htmlFor="edit-artist">Artis</label>
              <input
                id="edit-artist"
                type="text"
                required
                value={editingEvent.artist}
                onChange={(e) =>
                  setEditingEvent({ ...editingEvent, artist: e.target.value })
                }
              />
            </div>
            <div className="field">
              <label htmlFor="edit-venue">Venue</label>
              <input
                id="edit-venue"
                type="text"
                required
                value={editingEvent.venue}
                onChange={(e) =>
                  setEditingEvent({ ...editingEvent, venue: e.target.value })
                }
              />
            </div>
            <div className="field">
              <label htmlFor="edit-event-date">Tanggal Konser</label>
              <input
                id="edit-event-date"
                type="datetime-local"
                required
                value={toLocalDatetimeInput(editingEvent.eventDate)}
                onChange={(e) =>
                  setEditingEvent({ ...editingEvent, eventDate: e.target.value })
                }
              />
            </div>
            <div className="field">
              <label htmlFor="edit-sale-start">Mulai Penjualan</label>
              <input
                id="edit-sale-start"
                type="datetime-local"
                required
                value={toLocalDatetimeInput(editingEvent.saleStartTime)}
                onChange={(e) =>
                  setEditingEvent({ ...editingEvent, saleStartTime: e.target.value })
                }
              />
            </div>
            <div className="field">
              <label htmlFor="edit-status">Status</label>
              <select
                id="edit-status"
                value={editingEvent.status}
                onChange={(e) =>
                  setEditingEvent({
                    ...editingEvent,
                    status: e.target.value as ConcertEvent["status"],
                  })
                }
              >
                <option value="UPCOMING">UPCOMING</option>
                <option value="ON_SALE">ON_SALE</option>
                <option value="ENDED">ENDED</option>
              </select>
            </div>
          </div>
          <div>
            <button
              type="submit"
              className="btn btn-primary"
              disabled={updatingId === editingEvent.eventId}
            >
              {updatingId === editingEvent.eventId ? "Menyimpan..." : "Simpan Perubahan"}
            </button>
          </div>
        </form>
      )}

      <div>
        <h3>Kelola Konser Terdaftar ({events.length})</h3>
        {events.length === 0 ? (
          <p className="muted">Belum ada konser yang terdaftar.</p>
        ) : (
          <div className="grid">
            {events.map((ev) => (
              <article key={ev.eventId} className="card">
                <div className="row">
                  <strong>{ev.title}</strong>
                  <span className={`badge badge-${ev.status.toLowerCase()}`}>{ev.status}</span>
                </div>
                <div className="muted">
                  {ev.eventId} &middot; {ev.artist} &middot; {ev.venue}
                </div>
                <div className="nav">
                  {(["UPCOMING", "ON_SALE", "ENDED"] as const).map((st) => (
                    <button
                      key={st}
                      type="button"
                      className={ev.status === st ? "btn btn-primary" : "btn"}
                      disabled={updatingId === ev.eventId || ev.status === st}
                      onClick={() => handleQuickStatus(ev.eventId, st)}
                    >
                      {st}
                    </button>
                  ))}
                  <button
                    type="button"
                    className="btn"
                    onClick={() => setEditingEvent(ev)}
                  >
                    Edit Detail
                  </button>
                </div>
              </article>
            ))}
          </div>
        )}
      </div>
    </section>
  );
}
