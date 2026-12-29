"use client";

import { useEffect, useRef, useState, type PointerEvent, type ReactNode } from "react";
import { ChevronLeft, ChevronRight, ExternalLink, Loader2 } from "lucide-react";
import { useTranslation } from "react-i18next";
import { photoImportSourceUrl, type CropBox, type PdfImportQuestion } from "@/lib/question-bank-pdf-api";
import {
  loadPdfjs,
  pdfjsCMapUrl,
  pdfjsWasmUrl,
  type PdfDocument,
  type PdfPageProxy,
  type Pdfjs,
} from "@/lib/pdfjs-loader";

function PdfImportCanvas({ document, page }: { document: PdfDocument; page: number }) {
  const { t } = useTranslation();
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [status, setStatus] = useState<"loading" | "ready" | "failed">("loading");

  useEffect(() => {
    let cancelled = false;
    let render: ReturnType<PdfPageProxy["render"]> | undefined;
    void document.getPage(page).then(async originalPage => {
      const canvas = canvasRef.current;
      if (cancelled || !canvas) return;

      const size = originalPage.getViewport({ scale: 1 });
      const scale = 1600 / Math.max(size.width, size.height);
      const viewport = originalPage.getViewport({ scale });
      canvas.width = Math.ceil(viewport.width);
      canvas.height = Math.ceil(viewport.height);
      render = originalPage.render({ canvas, viewport });
      await render.promise;
      if (!cancelled) setStatus("ready");
    }).catch(() => {
      if (!cancelled) setStatus("failed");
    });

    return () => {
      cancelled = true;
      render?.cancel();
    };
  }, [document, page]);

  return (
    <>
      {status === "loading" && <PreviewLoading />}
      {status === "failed" && <PreviewFailed />}
      <canvas
        ref={canvasRef}
        hidden={status !== "ready"}
        role="img"
        aria-label={t("Original PDF page {{page}}", { page })}
        className="mx-auto h-auto max-w-full bg-white shadow-sm"
      />
    </>
  );
}

function PreviewLoading() {
  const { t } = useTranslation();
  return (
    <p role="status" className="flex min-h-40 items-center justify-center gap-2 text-sm text-muted-foreground">
      <Loader2 size={16} className="animate-spin" />
      {t("Loading PDF preview…")}
    </p>
  );
}

function PreviewFailed() {
  const { t } = useTranslation();
  return (
    <p role="status" className="p-4 text-sm text-muted-foreground">
      {t("Could not preview this page. Open the original PDF to check it.")}
    </p>
  );
}

function PhotoPreview({ url, page }: { url: string; page: number }) {
  const { t } = useTranslation();
  const [unavailable, setUnavailable] = useState(false);
  return unavailable ? (
    <p role="status" className="p-4 text-sm text-muted-foreground">{t("Could not preview this photo.")}</p>
  ) : (
    // The original is scoped by the session cookie and fetched directly by the browser.
    // eslint-disable-next-line @next/next/no-img-element
    <img src={url} alt={t("Photo {{page}}", { page })} onError={() => setUnavailable(true)} className="mx-auto h-auto max-w-full shadow-sm" />
  );
}

type CropField = "figure_crop" | "answer_crop";
const cropLabels = { figure_crop: "Select question figure", answer_crop: "Select handwritten work" } as const;

function CropSelection({ question, children, onChange, disabled, allowAnswerCrop = true }: {
  question: PdfImportQuestion;
  children: ReactNode;
  onChange: (patch: Partial<PdfImportQuestion>) => void;
  disabled: boolean;
  allowAnswerCrop?: boolean;
}) {
  const { t } = useTranslation();
  const [mode, setMode] = useState<CropField | null>(null);
  const start = useRef<[number, number] | null>(null);
  const [selection, setSelection] = useState<CropBox | null>(null);
  const fields: CropField[] = allowAnswerCrop ? ["figure_crop", "answer_crop"] : ["figure_crop"];
  function point(event: PointerEvent<HTMLDivElement>): [number, number] {
    const rect = event.currentTarget.getBoundingClientRect();
    const bound = (value: number) => Math.round(Math.min(1, Math.max(0, value)) * 1000);
    return [bound((event.clientX - rect.left) / rect.width), bound((event.clientY - rect.top) / rect.height)];
  }
  function rectangle(event: PointerEvent<HTMLDivElement>): CropBox {
    const [a, b] = start.current!;
    const [x, y] = point(event);
    return [Math.min(a, x), Math.min(b, y), Math.max(a, x), Math.max(b, y)];
  }
  return (
    <>
      <div className="mb-2 flex flex-wrap items-center gap-2 text-xs">
        {fields.map(field => (
          <button key={field} type="button" disabled={disabled} aria-pressed={mode === field}
            onClick={() => setMode(mode === field ? null : field)}
            className={`rounded-md border px-2 py-1 disabled:opacity-40 ${mode === field ? "border-primary bg-primary/10" : "border-border"}`}>
            {t(cropLabels[field])}
          </button>
        ))}
        {mode && question[mode] && (
          <button type="button" disabled={disabled} onClick={() => onChange({ [mode]: null })} className="text-primary">{t("Clear selection")}</button>
        )}
      </div>
      <div className="relative mx-auto w-fit max-w-full">
        {children}
        <div className={`absolute inset-0 ${mode && !disabled ? "touch-none cursor-crosshair" : "pointer-events-none"}`}
          onPointerDown={event => {
            if (!mode || disabled || !event.isPrimary || event.button !== 0) return;
            event.currentTarget.setPointerCapture(event.pointerId);
            start.current = point(event);
            setSelection(rectangle(event));
          }}
          onPointerMove={event => { if (event.isPrimary && start.current) setSelection(rectangle(event)); }}
          onPointerCancel={() => { start.current = null; setSelection(null); }}
          onPointerUp={event => {
            if (!event.isPrimary || !start.current || !mode) return;
            const box = rectangle(event);
            start.current = null;
            setSelection(null);
            if (box[2] - box[0] >= 10 && box[3] - box[1] >= 10) onChange({ [mode]: box });
          }}>
          {fields.map(field => {
            const box = field === mode && selection ? selection : question[field];
            return box && <div key={field} aria-label={t(cropLabels[field])}
              className={`pointer-events-none absolute border-2 ${field === "figure_crop" ? "border-blue-500 bg-blue-500/10" : "border-amber-500 bg-amber-500/10"}`}
              style={{ left: `${box[0]/10}%`, top: `${box[1]/10}%`, width: `${(box[2]-box[0])/10}%`, height: `${(box[3]-box[1])/10}%` }} />;
          })}
        </div>
      </div>
    </>
  );
}

export default function PdfImportPreview({
  url,
  photoSourceId,
  page,
  pageCount,
  onPageChange,
  cropQuestion,
  onCrop,
  allowAnswerCrop = true,
  disabled = false,
}: {
  url: string;
  photoSourceId?: string;
  page: number;
  pageCount: number;
  onPageChange: (page: number) => void;
  cropQuestion?: PdfImportQuestion;
  onCrop?: (patch: Partial<PdfImportQuestion>) => void;
  allowAnswerCrop?: boolean;
  disabled?: boolean;
}) {
  const { t } = useTranslation();
  const [loaded, setLoaded] = useState<{ url: string; document: PdfDocument | null } | null>(null);

  useEffect(() => {
    if (photoSourceId) return;
    let cancelled = false;
    let task: ReturnType<Pdfjs["getDocument"]> | undefined;
    void loadPdfjs().then(async pdfjs => {
      if (cancelled) return;
      task = pdfjs.getDocument({
        url,
        withCredentials: true,
        rangeChunkSize: 1 << 20,
        wasmUrl: pdfjsWasmUrl(),
        cMapUrl: pdfjsCMapUrl(),
        cMapPacked: true,
      });
      const document = await task.promise;
      if (!cancelled) setLoaded({ url, document });
    }).catch(() => {
      if (!cancelled) setLoaded({ url, document: null });
    });

    return () => {
      cancelled = true;
      void task?.destroy().catch(() => {});
    };
  }, [url, photoSourceId]);

  const count = !photoSourceId && loaded?.url === url ? loaded.document?.numPages ?? pageCount : pageCount;
  const currentPage = Math.max(1, Math.min(page, count || 1));
  const photoUrl = photoSourceId ? photoImportSourceUrl(photoSourceId, currentPage) : undefined;
  const sourceLabel = t(photoUrl ? "Original photos" : "Original PDF");
  const preview = photoUrl ? <PhotoPreview key={photoUrl} url={photoUrl} page={currentPage} />
    : loaded?.url !== url ? <PreviewLoading />
    : loaded.document ? <PdfImportCanvas key={currentPage} document={loaded.document} page={currentPage} />
    : <PreviewFailed />;

  return (
    <section className="min-w-0 overflow-hidden rounded-xl border border-border bg-muted/20" aria-label={sourceLabel}>
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 border-b border-border bg-card px-3 py-2">
        <div className="flex items-center gap-1 text-sm">
          <button
            type="button"
            aria-label={t(photoUrl ? "Previous photo" : "Previous page")}
            disabled={currentPage <= 1}
            onClick={() => onPageChange(currentPage - 1)}
            className="rounded-md p-1.5 hover:bg-muted disabled:opacity-40"
          >
            <ChevronLeft size={16} />
          </button>
          <span>{count ? t(photoUrl ? "Photo {{page}} of {{pages}}" : "Page {{page}} of {{pages}}", { page: currentPage, pages: count }) : sourceLabel}</span>
          <button
            type="button"
            aria-label={t(photoUrl ? "Next photo" : "Next page")}
            disabled={!count || currentPage >= count}
            onClick={() => onPageChange(currentPage + 1)}
            className="rounded-md p-1.5 hover:bg-muted disabled:opacity-40"
          >
            <ChevronRight size={16} />
          </button>
        </div>
        <a
          href={photoUrl ?? `${url}#page=${currentPage}`}
          target="_blank"
          rel="noreferrer"
          className="inline-flex items-center gap-1.5 rounded-md px-2 py-1.5 text-xs text-primary hover:bg-primary/10"
        >
          {t(photoUrl ? "Open original photo" : "Open original PDF")}
          <ExternalLink size={13} aria-hidden="true" />
        </a>
      </div>
      <div className="max-h-[60vh] overflow-auto p-3 lg:max-h-[75vh]">
        {cropQuestion && cropQuestion.page === currentPage && onCrop
          ? <CropSelection key={`${cropQuestion.id}:${currentPage}`} question={cropQuestion} onChange={onCrop} disabled={disabled} allowAnswerCrop={allowAnswerCrop}>{preview}</CropSelection>
          : preview}
      </div>
    </section>
  );
}
