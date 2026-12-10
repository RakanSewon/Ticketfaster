import { useCallback, useEffect, useState } from "react";
import { AdminPanel } from "./components/AdminPanel";
import { AuthPanel } from "./components/AuthPanel";
import { EventDetail } from "./components/EventDetail";
import { MyOrders } from "./components/MyOrders";
import { APP_CONFIG } from "./config";
import { ConcertEvent, fetchEvents } from "./services/api";
import { AuthSession, isAdminSession, loadSession, signOut } from "./services/cognito";

type View = "events" | "detail" | "orders" | "admin" | "auth";

export default function App() {
  const [session, setSession] = useState<AuthSession | null>(() => loadSession());
  const [view, setView] = useState<View>("events");
  const [selectedEventId, setSelectedEventId] = useState<string | null>(null);
  const [events, setEvents] = useState<ConcertEvent[]>([]);
  const [loadingEvents, setLoadingEvents] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const isAdmin = isAdminSession(session);

  const loadEvents = useCallback(async () => {
    if (!APP_CONFIG.apiEndpoint) {
      setLoadingEvents(false);
      return;
    }
    try {
      const data = await fetchEvents();
      setEvents(data.events);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Gagal memuat daftar konser");
    } finally {
      setLoadingEvents(false);
    }
  }, []);

  useEffect(() => {
    loadEvents();
  }, [loadEvents]);

  function handleLogout() {
    signOut();
    setSession(null);
    setView("events");
  }

  return (
    <div className="container">
      <header className="header">
        <h1 className="brand">Ticketfaster Serverless</h1>
        <nav className="nav" aria-label="Navigasi utama">
          <button type="button" className="btn" onClick={() => setView("events")}>
            Daftar Konser
          </button>
          {session && (
            <button type="button" className="btn" onClick={() => setView("orders")}>
              Tiket Saya
            </button>
          )}
          {isAdmin && (
            <button type="button" className="btn btn-primary" onClick={() => setView("admin")}>
              Panel Admin
            </button>
          )}
          {session ? (
            <>
              <span className="muted">
                {session.email}
                {isAdmin ? " (Admin)" : ""}
              </span>
              <button type="button" className="btn btn-danger" onClick={handleLogout}>
                Keluar
              </button>
            </>
          ) : (
            <button type="button" className="btn btn-primary" onClick={() => setView("auth")}>
              Masuk / Daftar
            </button>
          )}
        </nav>
      </header>

      {!APP_CONFIG.apiEndpoint && (
        <div className="alert alert-error" role="alert">
          Konfigurasi belum diisi. Salin <code>.env.example</code> menjadi <code>.env</code> dan isi{" "}
          <code>VITE_API_ENDPOINT</code> serta <code>VITE_COGNITO_CLIENT_ID</code>.
        </div>
      )}

      {view === "auth" && (
        <AuthPanel
          onAuthenticated={(newSession) => {
            setSession(newSession);
            setView(selectedEventId ? "detail" : "events");
          }}
        />
      )}

      {view === "events" && (
        <section>
          <h2>Konser Tersedia</h2>
          {error && (
            <div className="alert alert-error" role="alert">
              {error}
            </div>
          )}
          {loadingEvents ? (
            <p className="muted">Memuat daftar konser...</p>
          ) : events.length === 0 ? (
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
                    {ev.artist} &middot; {ev.venue}
                  </div>
                  <div className="muted">{new Date(ev.eventDate).toLocaleString("id-ID")}</div>
                  <button
                    type="button"
                    className="btn btn-primary"
                    onClick={() => {
                      setSelectedEventId(ev.eventId);
                      setView("detail");
                    }}
                  >
                    Lihat Tiket
                  </button>
                </article>
              ))}
            </div>
          )}
        </section>
      )}

      {view === "detail" && selectedEventId && (
        <EventDetail
          eventId={selectedEventId}
          session={session}
          onBack={() => setView("events")}
          onRequireAuth={() => setView("auth")}
          onGoToOrders={() => setView("orders")}
        />
      )}

      {view === "orders" && session && <MyOrders session={session} />}

      {view === "admin" && session && isAdmin && (
        <AdminPanel session={session} events={events} onEventsChanged={loadEvents} />
      )}
    </div>
  );
}
