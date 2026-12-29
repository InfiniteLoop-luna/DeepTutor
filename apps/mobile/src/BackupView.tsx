import { useState } from "react";
import { Capacitor } from "@capacitor/core";
import { Download, FileCheck2, FolderOpen, ShieldCheck } from "lucide-react";
import { backupLimit, createBackup, previewRestore } from "./backup";
import { photoIds } from "./photos";
import { TopBar } from "./shared";
import { currentUser, effectiveNotes, type Change, type StudyData, type StudyStore } from "./study";

async function exportFile(json: string, learner: string) {
  const path = "DeepTutor-" + learner + "-" + new Date().toISOString().replace(/[:.]/g, "-") + ".json";
  if (!Capacitor.isNativePlatform()) {
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob([json], { type: "application/json" }));
    link.download = path;
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(link.href), 30_000);
    return "已请求下载，请在下载列表中确认文件。";
  }

  const { Directory, Encoding, Filesystem } = await import("@capacitor/filesystem");
  const { Share } = await import("@capacitor/share");
  const file = { path, directory: Directory.Cache };
  try {
    const { uri } = await Filesystem.writeFile({ ...file, encoding: Encoding.UTF8, data: json });
    await Share.share({ files: [uri] });
    return "已完成导出，请确认备份的保存位置。";
  } catch (e) {
    if ((e as Error).message === "Share canceled") return "已取消导出";
    throw new Error("导出未完成，请检查本机空间后重试");
  } finally {
    await Filesystem.deleteFile(file).catch(() => undefined);
  }
}

export function BackupView({ data, readPhoto, back, restore, saving }: {
  data: StudyData; readPhoto: StudyStore["readPhoto"]; back: () => void;
  restore: (change: Change) => void; saving: boolean;
}) {
  const [preview, setPreview] = useState<ReturnType<typeof previewRestore> | null>(null);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");
  const [status, setStatus] = useState("");
  const busy = working || saving;

  async function processFile(file?: File) {
    setWorking(true);
    setStatus("");
    setPreview(null);
    setError("");
    try {
      if (file) {
        if (file.size > backupLimit) throw new Error("请选择 32 MiB 以内的备份文件");
        const plan = previewRestore(await file.text(), data);
        for (const photo of plan.change.photos ?? []) {
          const image = new Image();
          image.src = "data:image/jpeg;base64," + photo.data;
          await image.decode().catch(() => { throw new Error("备份中有无法打开的图片"); });
        }
        setPreview(plan);
      } else {
        setStatus(await exportFile(await createBackup(data, readPhoto), currentUser(data)));
      }
    } catch (e) {
      setError(e instanceof SyntaxError ? "无法读取 JSON，请检查备份文件" : (e as Error).message);
    } finally {
      setWorking(false);
    }
  }

  return <>
    <TopBar title="备份与恢复" back={() => { if (!busy) back(); }} />
    <section className="panel backup-card">
      <div className="row"><span className="icon blue"><ShieldCheck /></span><h2>{currentUser(data)} 的学习数据</h2></div>
      <div className="stats">
        <div><b>{data.questions.length}</b>共享题目</div>
        <div><b>{data.attempts.length}</b>作答记录</div>
        <div><b>{photoIds(data.questions).size}</b>图片</div>
      </div>
      <button className="primary full" disabled={busy} onClick={() => void processFile()}>
        <Download size={19}/>导出备份
      </button>
      <p>包含共享题库、显示设置、{Object.keys(effectiveNotes(data) ?? {}).length} 题的 AI 学习资料和当前用户的进度。两位用户请分别备份。备份未加密，不含密钥或配对凭证。{Capacitor.isNativePlatform() && "在分享菜单中选“存储到文件”即可保存。"}</p>
    </section>
    <div className="section-title"><h2>导入离线题库或恢复备份</h2></div>
    <label className="file-picker backup-picker">
      <FolderOpen size={25} /><strong>选择学习备份</strong>
      <input aria-label="选择学习备份" type="file" accept=".json,application/json" disabled={busy}
        onChange={e => {
          const file = e.target.files?.[0];
          e.target.value = "";
          if (file) void processFile(file);
        }} />
    </label>
    {working && <p role="status" className="backup-hint">正在处理文件，请稍候…</p>}
    {status && <p role="status" className="backup-hint">{status}</p>}
    {error && <p className="error" role="alert">{error}</p>}
    {preview ? <section className="panel backup-card restore-preview">
      <div className="row"><FileCheck2 size={22}/><b>恢复至 {currentUser(data)}</b></div>
      <p>题库由两人共享。旧版备份中的作答和练习进度会归入当前用户。</p>
      <p>{new Date(preview.createdAt).toLocaleString("zh-CN")} · 含 {preview.photoCount} 张图片</p>
      <h3>新增 {preview.questionCount} 题、{preview.attemptCount} 条作答</h3>
      {!!preview.updatedCount && <p>补全 {preview.updatedCount} 题的课本章节或原题解析</p>}
      {!!preview.noteCount && <p>补全 {preview.noteCount} 题的 AI 学习资料，保留本机已有的解析和诊断。</p>}
      <p>{(preview.skippedQuestions > 0 || preview.skippedAttempts > 0) &&
        "跳过 " + preview.skippedQuestions + " 道重复题和 " + preview.skippedAttempts + " 条重复作答。"}
        {preview.progress}。</p>
      <div className="row">
        <button className="secondary" disabled={busy} onClick={() => setPreview(null)}>取消</button>
        <button className="primary grow" disabled={busy} onClick={() => restore(preview.change)}>
          {saving ? "正在恢复…" : "确认合并"}
        </button>
      </div>
    </section> : <p className="backup-hint">支持 32 MiB 以内的离线题库包和学习备份。可先预览再合并，已有题目和作答会保留。</p>}
  </>;
}
