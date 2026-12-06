import { FormEvent, useState } from "react";
import { AuthSession, confirmSignUp, signIn, signUp } from "../services/cognito";

interface AuthPanelProps {
  onAuthenticated: (session: AuthSession) => void;
}

type Mode = "login" | "signup" | "confirm";

export function AuthPanel({ onAuthenticated }: AuthPanelProps) {
  const [mode, setMode] = useState<Mode>("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [loading, setLoading] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setLoading(true);
    setError(null);
    setMessage(null);

    try {
      if (mode === "login") {
        const session = await signIn(email.trim(), password);
        onAuthenticated(session);
      } else if (mode === "signup") {
        await signUp(email.trim(), password);
        setMessage("Registrasi berhasil. Masukkan kode verifikasi yang dikirim ke email Anda.");
        setMode("confirm");
      } else {
        await confirmSignUp(email.trim(), code.trim());
        setMessage("Akun terkonfirmasi. Silakan login.");
        setMode("login");
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Terjadi kesalahan autentikasi");
    } finally {
      setLoading(false);
    }
  }

  return (
    <section className="card" style={{ maxWidth: 440, margin: "0 auto" }}>
      <div className="row">
        <h2 style={{ margin: 0 }}>
          {mode === "login" ? "Masuk" : mode === "signup" ? "Daftar Akun" : "Verifikasi Email"}
        </h2>
        <div className="nav">
          <button type="button" className="btn" onClick={() => setMode("login")}>
            Masuk
          </button>
          <button type="button" className="btn" onClick={() => setMode("signup")}>
            Daftar
          </button>
          <button type="button" className="btn" onClick={() => setMode("confirm")}>
            Verifikasi
          </button>
        </div>
      </div>

      {message && (
        <div className="alert" role="status">
          {message}
        </div>
      )}
      {error && (
        <div className="alert alert-error" role="alert">
          {error}
        </div>
      )}

      <form onSubmit={handleSubmit}>
        <div className="field">
          <label htmlFor="auth-email">Email</label>
          <input
            id="auth-email"
            type="email"
            required
            autoComplete="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
          />
        </div>

        {mode !== "confirm" && (
          <div className="field">
            <label htmlFor="auth-password">Password</label>
            <input
              id="auth-password"
              type="password"
              required
              minLength={8}
              autoComplete={mode === "login" ? "current-password" : "new-password"}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </div>
        )}

        {mode === "confirm" && (
          <div className="field">
            <label htmlFor="auth-code">Kode Verifikasi</label>
            <input
              id="auth-code"
              type="text"
              required
              autoComplete="one-time-code"
              value={code}
              onChange={(e) => setCode(e.target.value)}
            />
          </div>
        )}

        <button type="submit" className="btn btn-primary" disabled={loading}>
          {loading
            ? "Memproses..."
            : mode === "login"
              ? "Masuk"
              : mode === "signup"
                ? "Buat Akun"
                : "Konfirmasi"}
        </button>
      </form>
    </section>
  );
}
