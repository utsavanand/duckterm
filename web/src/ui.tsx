import { createContext, useCallback, useContext, useState } from "react";

// ── Modal ──────────────────────────────────────────────────────────────
export function Modal({
  title,
  onClose,
  children,
  width = 480,
  side = false,
}: {
  title: string;
  onClose: () => void;
  children: React.ReactNode;
  width?: number;
  // a full-height panel at the right edge, the page still in view beside it
  side?: boolean;
}) {
  return (
    <div
      data-native-browser-overlay
      onClick={onClose}
      style={{
        position: "fixed",
        inset: 0,
        background: "rgba(0,0,0,0.5)",
        display: "flex",
        alignItems: side ? "stretch" : "center",
        justifyContent: side ? "flex-end" : "center",
        zIndex: 100,
      }}
    >
      <div
        onClick={(e) => e.stopPropagation()}
        style={{
          background: "var(--card)",
          color: "var(--text)",
          borderRadius: side ? 0 : 16,
          padding: 28,
          width,
          maxWidth: side ? "100vw" : "90vw",
          maxHeight: side ? "100vh" : "85vh",
          boxSizing: "border-box",
          overflowY: "auto",
          boxShadow: "0 24px 60px -12px rgba(0,0,0,0.45)",
          border: "1px solid var(--border)",
        }}
      >
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            marginBottom: 20,
          }}
        >
          <h2
            style={{
              margin: 0,
              fontSize: "1.1875rem",
              fontWeight: 600,
              letterSpacing: "-0.01em",
            }}
          >
            {title}
          </h2>
          <button onClick={onClose} style={iconBtn}>
            ✕
          </button>
        </div>
        {children}
      </div>
    </div>
  );
}

const iconBtn: React.CSSProperties = {
  border: "none",
  background: "transparent",
  fontSize: "1rem",
  cursor: "pointer",
  color: "#6b7280",
};

// ── Form fields ────────────────────────────────────────────────────────
export function Field({
  label,
  children,
}: {
  label: string;
  children: React.ReactNode;
}) {
  return (
    <label style={{ display: "block", marginBottom: 12 }}>
      <span
        style={{
          display: "block",
          fontSize: "0.8125rem",
          color: "var(--text-soft)",
          marginBottom: 4,
        }}
      >
        {label}
      </span>
      {children}
    </label>
  );
}

export const inputStyle: React.CSSProperties = {
  width: "100%",
  padding: "10px 12px",
  border: "1px solid var(--border-strong)",
  borderRadius: 8,
  fontSize: "0.875rem",
  boxSizing: "border-box",
  background: "var(--bg)",
  color: "var(--text)",
};

export function Button({
  children,
  onClick,
  variant = "primary",
  disabled,
  size = "md",
  type,
}: {
  children: React.ReactNode;
  onClick?: () => void;
  variant?: "primary" | "ghost" | "danger";
  disabled?: boolean;
  size?: "sm" | "md";
  // a Button inside a <form> submits it unless told otherwise; browse, pick and
  // cancel controls pass "button". The default stays the browser's.
  type?: "button" | "submit";
}) {
  const cls = `rd-btn rd-btn-${variant}${size === "sm" ? " rd-btn-sm" : ""}`;
  return (
    <button className={cls} type={type} onClick={onClick} disabled={disabled}>
      {children}
    </button>
  );
}

// ── Toast ──────────────────────────────────────────────────────────────
type Toast = { id: number; text: string; kind: "ok" | "err" };
const ToastCtx = createContext<(text: string, kind?: "ok" | "err") => void>(
  () => {},
);

export function useToast() {
  return useContext(ToastCtx);
}

export function ToastProvider({ children }: { children: React.ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const push = useCallback((text: string, kind: "ok" | "err" = "ok") => {
    const id = Date.now() + Math.floor(performance.now());
    setToasts((t) => [...t, { id, text, kind }]);
    setTimeout(() => setToasts((t) => t.filter((x) => x.id !== id)), 4000);
  }, []);
  return (
    <ToastCtx.Provider value={push}>
      {children}
      <div style={{ position: "fixed", bottom: 20, right: 20, zIndex: 200 }}>
        {toasts.map((t) => (
          <div
            key={t.id}
            style={{
              background: t.kind === "err" ? "#fef2f2" : "#f0fdf4",
              color: t.kind === "err" ? "#991b1b" : "#166534",
              border: `1px solid ${t.kind === "err" ? "#fecaca" : "#bbf7d0"}`,
              borderRadius: 8,
              padding: "10px 14px",
              marginTop: 8,
              fontSize: "0.875rem",
              maxWidth: 360,
              boxShadow: "0 4px 12px rgba(0,0,0,0.1)",
            }}
          >
            {t.text}
          </div>
        ))}
      </div>
    </ToastCtx.Provider>
  );
}
