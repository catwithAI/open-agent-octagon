import { useEffect } from "react";

export interface LightboxImage {
  src: string;
  alt: string;
  caption?: string;
}

interface LightboxProps {
  image: LightboxImage | null;
  onClose: () => void;
}

/** 截图高清放大 Lightbox：点击遮罩、关闭按钮或按 Esc 关闭。 */
export function Lightbox({ image, onClose }: LightboxProps) {
  useEffect(() => {
    if (!image) return;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [image, onClose]);

  if (!image) return null;

  return (
    <div
      className="lightbox-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="截图放大预览"
      onClick={onClose}
    >
      <button
        type="button"
        className="lightbox-close"
        aria-label="关闭截图预览"
        onClick={onClose}
      >
        ×
      </button>
      <figure className="lightbox-figure" onClick={(event) => event.stopPropagation()}>
        <img className="lightbox-img" src={image.src} alt={image.alt} />
        <figcaption className="lightbox-caption">{image.caption ?? image.alt}</figcaption>
      </figure>
    </div>
  );
}
