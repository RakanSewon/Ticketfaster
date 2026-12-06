import { useEffect, useState } from "react";
import QRCode from "qrcode";

interface QrCodeProps {
  value: string;
  size?: number;
  label?: string;
}

export function QrCode({ value, size = 160, label }: QrCodeProps) {
  const [dataUrl, setDataUrl] = useState<string>("");

  useEffect(() => {
    let active = true;
    QRCode.toDataURL(value, { width: size, margin: 1 })
      .then((url) => {
        if (active) setDataUrl(url);
      })
      .catch(() => {
        if (active) setDataUrl("");
      });
    return () => {
      active = false;
    };
  }, [value, size]);

  if (!dataUrl) {
    return <p className="muted">Menyiapkan QR Code...</p>;
  }

  return (
    <img
      src={dataUrl}
      width={size}
      height={size}
      alt={label || `QR Code e-ticket ${value}`}
      style={{
        display: "block",
        borderRadius: "0.5rem",
        background: "#ffffff",
        padding: "0.35rem",
      }}
    />
  );
}
