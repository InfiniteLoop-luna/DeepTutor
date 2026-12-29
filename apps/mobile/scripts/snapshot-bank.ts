import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { parseArgs } from "node:util";
import { makeSnapshot } from "./snapshot";

try {
  const { values: { db, out, stage } } = parseArgs({ options: {
    db: { type: "string" }, out: { type: "string" }, stage: { type: "string" },
  } });
  if (!db || !!out === !!stage) {
    throw new Error("用法  npm run snapshot:bank -- --db <工作区数据库> --out <新备份.json>");
  }
  const { text, count, photoCount, regions, missing, noteCount, staleNotes } = await makeSnapshot(db, undefined, !!out);
  const file = stage ? join(stage, "ios/App/public/offline-bank.json") : out!;
  mkdirSync(dirname(file), { recursive: true, mode: 0o700 });
  writeFileSync(file, text, { flag: "wx", mode: 0o600 });
  if (stage) {
    const index = join(dirname(file), "index.html");
    const html = readFileSync(index, "utf8");
    if (!html.includes("</head>") || html.includes("deeptutor-bank")) throw new Error("请重新准备 iOS 工程");
    const marker = '<meta name="deeptutor-bank" content="' + JSON.parse(text).checksum + '" />';
    writeFileSync(index, html.replace("</head>", marker + "\n  </head>"));
  }
  console.log("已核验 " + count + " 题，含 " + missing + " 道待补答案题。" +
    regions + " 处插图已保存为 " + photoCount + " 张本机图片。");
  if (out) {
    console.log(noteCount + " 道题含个人 AI 学习资料。请妥善保管这份明文备份。");
    if (staleNotes) console.log("有 " + staleNotes + " 份 AI 资料与当前版本不符，已跳过这些资料，保留题目。");
    console.log("在 iPhone 的「记录 → 备份与恢复 → 选择学习备份」中打开\n" + out);
  }
} catch (error) {
  const e = error as NodeJS.ErrnoException;
  console.error(e.code === "EEXIST" ? "文件已存在，请另选文件名" : e.message);
  process.exitCode = 1;
}
