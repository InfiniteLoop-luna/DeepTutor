import { createContext, useContext, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Capacitor } from "@capacitor/core";
import { Camera as CameraIcon, ImagePlus, Maximize2, Trash2, X, ZoomIn, ZoomOut } from "lucide-react";
import { parsePhoto, type Photo } from "./photos";
import type { StudyStore } from "./study";

export const PhotoReader = createContext<StudyStore["readPhoto"] | null>(null);

function Picture({ data, label }: { data: string; label: string }) {
  const [open, setOpen] = useState(false);
  const [zoom, setZoom] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  const close = useRef<HTMLButtonElement>(null);
  const src = "data:image/jpeg;base64," + data;

  useEffect(() => {
    if (!open) return;
    const trigger = button.current;
    const overflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    close.current?.focus();
    const handle = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    window.addEventListener("keydown", handle);
    return () => {
      window.removeEventListener("keydown", handle);
      document.body.style.overflow = overflow;
      trigger?.focus({ preventScroll: true });
    };
  }, [open]);

  return <>
    <button type="button" ref={button} className="picture" aria-label={"放大" + label}
      onClick={() => { setZoom(false); setOpen(true); }}>
      <img src={src} alt={label} /><span><Maximize2 size={13} />点击放大</span>
    </button>
    {open && createPortal(<div role="dialog" aria-modal="true" aria-label={label} className="viewer">
      <div className="row">
        <button type="button" ref={close} onClick={() => setOpen(false)}><X size={20}/>关闭</button>
        <button type="button" onClick={() => setZoom(!zoom)}>
          {zoom ? <><ZoomOut size={20}/>适应屏幕</> : <><ZoomIn size={20}/>放大两倍</>}
        </button>
      </div>
      <div className={zoom ? "zoomed" : ""}>
        <img alt={label} src={src} onClick={() => setZoom(!zoom)} />
      </div>
    </div>, document.body)}
  </>;
}

export function SavedPhoto({ hash, label }: { hash: string; label: string }) {
  const read = useContext(PhotoReader)!;
  const [image, setImage] = useState<Photo>();
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let current = true;
    setFailed(false);
    void read(hash).then(data => {
      if (current) setImage(parsePhoto(data, hash));
    }).catch(() => { if (current) setFailed(true); });
    return () => { current = false; };
  }, [hash, read]);
  if (failed) return <p className="error" role="alert">{label}读取失败，请尝试从备份恢复。</p>;
  if (image?.hash !== hash) return <p className="muted">正在读取{label}…</p>;
  return <Picture data={image.data} label={label}/>;
}

// Re-encode only the pixels, dropping the source file's metadata and path.
async function downsize(url: string) {
  const image = new Image();
  image.src = url;
  await image.decode();
  const ratio = Math.min(1, 1800 / Math.max(image.naturalWidth, image.naturalHeight));
  const canvas = document.createElement("canvas");
  canvas.width = Math.max(1, Math.round(image.naturalWidth * ratio));
  canvas.height = Math.max(1, Math.round(image.naturalHeight * ratio));
  try {
    const ctx = canvas.getContext("2d")!;
    ctx.fillStyle = "white";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
    const jpeg = canvas.toDataURL("image/jpeg", 0.85);
    return parsePhoto(jpeg.split(",")[1]);
  } finally {
    canvas.width = canvas.height = 0;
  }
}

async function nativeImage(camera: boolean) {
  const { Camera, MediaTypeSelection, CameraErrorCode } = await import("@capacitor/camera");
  const sizing = { targetWidth: 1800, targetHeight: 1800, quality: 95 };
  try {
    const media = camera
      ? await Camera.takePhoto({ ...sizing, correctOrientation: true, saveToGallery: false })
      : (await Camera.chooseFromGallery({ ...sizing, mediaType: MediaTypeSelection.Photo, allowMultipleSelection: false })).results[0];
    if (!media) return;
    if (!media.webPath) throw new Error("无法打开照片");
    return await downsize(media.webPath);
  } catch (error) {
    const code = (error as { code?: string }).code;
    if (code === CameraErrorCode.TakePhotoCancelled || code === CameraErrorCode.ChooseMediaCancelled) return;
    throw error;
  }
}

export function PhotoPicker({ solution, value, onChange, processing, onProcessing }: {
  solution?: boolean; value?: Photo; onChange: (photo?: Photo) => void;
  processing: boolean; onProcessing: (busy: boolean) => void;
}) {
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const capture = useRef<HTMLInputElement>(null);
  const gallery = useRef<HTMLInputElement>(null);
  const label = solution ? "答案图" : "题图";

  async function pick(camera: boolean, file?: File) {
    if (processing) return;
    if (!file && !Capacitor.isNativePlatform()) {
      (camera ? capture : gallery).current?.click();
      return;
    }
    setError("");
    setLoading(true);
    onProcessing(true);
    let url: string | undefined;
    try {
      if (file) {
        if (!/^image\/(jpeg|png|heic|heif|webp)$/i.test(file.type) || file.size > 25 * 1024 * 1024) {
          setError("请选择 25 MiB 以内的照片或截图");
          return;
        }
        url = URL.createObjectURL(file);
      }
      const photo = url ? await downsize(url) : await nativeImage(camera);
      if (photo) onChange(photo);
    } catch {
      setError("无法读取照片，请检查相机或相册权限，也可改用较小的 JPG 或 PNG 图片。");
    } finally {
      if (url) URL.revokeObjectURL(url);
      setLoading(false);
      onProcessing(false);
    }
  }

  return <div className="photo-picker">
    {value ? <>
      <div className="row">
        <b>{label}</b>
        <button type="button" className="link" disabled={processing} onClick={() => onChange()}>
          <Trash2 size={16}/>移除{label}
        </button>
      </div>
      <Picture label={label} data={value.data}/>
    </> : <div className="row">
      {[true, false].map(camera => <button key={String(camera)} type="button" className="secondary grow"
        disabled={processing} onClick={() => void pick(camera)}>
        {camera ? <><CameraIcon size={18}/>{solution ? "拍摄答案" : "拍摄题目"}</>
          : <><ImagePlus size={18}/>选择{label}</>}
      </button>)}
      {[true, false].map(camera => <input key={"file-" + camera} hidden ref={camera ? capture : gallery}
        type="file" accept="image/*" capture={camera ? "environment" : undefined} onChange={e => {
          const file = e.target.files?.[0];
          e.target.value = "";
          if (file) void pick(camera, file);
        }}/>)}
    </div>}
    {loading && <small role="status">正在处理图片…</small>}
    {error && <p className="error" role="alert">{error}</p>}
  </div>;
}
