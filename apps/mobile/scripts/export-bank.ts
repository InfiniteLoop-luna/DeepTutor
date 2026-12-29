import { parseArgs } from "node:util";
import { exportBank } from "./bank";

try {
  const { values } = parseArgs({ options: {
    db: { type: "string" },
    out: { type: "string" },
    tag: { type: "string" },
  } });
  if (!values.db || !values.out) {
    throw new Error("用法  npm run export:bank -- --db <工作区数据库> --out <新目录> [--tag <标签>]");
  }
  const { count, files, skipped } = exportBank(values.db, values.out, values.tag);
  for (const { id, reason } of skipped) console.warn("跳过题目 #" + id + "，" + reason);
  if (!count) throw new Error("没有符合条件的题目，未创建导出目录");
  console.log("已导出 " + count + " 道题到 " + files + " 个文件，跳过 " + skipped.length + " 道。");
  console.log(values.out);
} catch (error) {
  const e = error as NodeJS.ErrnoException;
  console.error(e.code === "EEXIST" ? "目标已存在，请指定一个新目录" : e.message);
  process.exitCode = 1;
}
