import { useTranslation } from "react-i18next";
import type { NotebookAnswerImage } from "@/lib/notebook-api";
import { scopedUrl } from "@/lib/workspace-scope";

export function NotebookAnswerImages({ images = [], workspaceId }: {
  images?: NotebookAnswerImage[];
  workspaceId?: string;
}) {
  const { t } = useTranslation();
  const stored = images.filter(image => image.url.startsWith("/files/attachments/"));
  if (!stored.length) return null;
  return (
    <div className="my-2 flex flex-wrap gap-2">
      {stored.map(image => {
        const url = scopedUrl(image.url, workspaceId);
        return (
          <a key={image.id || url} href={url} target="_blank" rel="noreferrer">
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img src={url} alt={t("Original handwritten work")} loading="lazy" className="max-h-32 max-w-full rounded-lg border border-border object-contain" />
          </a>
        );
      })}
    </div>
  );
}
