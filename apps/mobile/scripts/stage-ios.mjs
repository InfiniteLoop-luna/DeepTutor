// Prepare only the native project and its dependencies. No Expo SDK or
// installed node_modules are needed when retrying an existing submission.
import { cpSync, existsSync, mkdirSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const mobile = fileURLToPath(new URL("../", import.meta.url));
const native = "ios/App";
const project = "App.xcodeproj";
const read = (path) => readFileSync(join(mobile, path), "utf8").replace(/^\uFEFF/, "");
const json = (path) => JSON.parse(read(path));

// ITMS-90725 requires the iOS 27 SDK for uploads starting in April 2027.
// EAS "auto" has selected older Xcode images for this native project.
const minimumXcode = 27;

function checkBuildImages(mode) {
  const { production, preview } = json("eas.json").build;
  const images = {
    production: production.ios?.image,
    preview: preview.ios?.image ?? (preview.extends === "production" ? production.ios?.image : undefined),
  };
  const profiles = mode === "4" ? Object.keys(images) : [mode === "1" ? "preview" : "production"];
  for (const name of profiles) {
    const image = images[name] ?? "auto";
    const xcode = image.match(/^macos-[\w.-]+-xcode-(\d+)(?:\.\d+)*$/);
    if (!xcode || Number(xcode[1]) < minimumXcode) {
      throw new Error(`请在 eas.json 中为 ${name} 指定含 Xcode ${minimumXcode} 或更高版本的完整 iOS 镜像名。当前值为 ${image}。`);
    }
    console.log(`EAS ${name}  |  ${image}`);
  }
}

function stage(destination, mode, requestedId) {
  if (!["1", "2", "3", "4"].includes(mode) || readdirSync(destination).length) {
    throw new Error("请从 build-ios-ipa.bat 启动，在空目录准备工程。");
  }
  const copy = (source, target = source) =>
    cpSync(join(mobile, source), join(destination, target), { recursive: true });
  const write = (target, data) => {
    const path = join(destination, target);
    mkdirSync(dirname(path), { recursive: true });
    writeFileSync(path, typeof data === "string" ? data : JSON.stringify(data, null, 2) + "\n");
  };

  const pkg = json("package.json");
  if (mode !== "3") checkBuildImages(mode);
  const linkFile = "ios-build.local.json";
  const linked = existsSync(join(mobile, linkFile));
  const link = linked ? json(linkFile) : undefined;
  if ((mode === "3" || linked) && (!link?.projectId || !link.bundleIdentifier || !link.slug)) {
    throw new Error("请检查 ios-build.local.json 的项目关联和 Bundle ID。");
  }
  const pbx = read(`${native}/${project}/project.pbxproj`);
  const bundleId = link?.bundleIdentifier || requestedId || pbx.match(/PRODUCT_BUNDLE_IDENTIFIER = "?([^";]+)"?;/)?.[1];
  if (!bundleId || !/^[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$/.test(bundleId)) {
    throw new Error("Bundle ID 应使用点分隔的英文、数字或短横线，例如 com.example.deeptutor。");
  }
  const expo = {
    name: "DeepTutor",
    slug: link?.slug || "deeptutor-ios",
    version: pkg.version,
  };
  if (link) {
    if (link.owner) expo.owner = link.owner;
    expo.extra = { eas: { projectId: link.projectId } };
  }
  console.log(`DeepTutor ${pkg.version}  |  ${bundleId}  |  ${expo.slug}`);
  write("app.json", { expo });
  copy("eas.json");
  copy(".eas/build/ios.yml");
  copy("package.json");
  copy("package-lock.json");

  // EAS discovers ios/*.xcodeproj. Lift Capacitor's ios/App by one level
  // in this copy only, preserving the relative references used by Xcode.
  if (!pbx.includes("PRODUCT_BUNDLE_IDENTIFIER = ") || !pbx.includes("MARKETING_VERSION = ")) {
    throw new Error("无法识别 Xcode 版本或 Bundle ID 设置。");
  }
  write(`ios/${project}/project.pbxproj`, pbx
    .replace(/PRODUCT_BUNDLE_IDENTIFIER = [^;]+;/g, `PRODUCT_BUNDLE_IDENTIFIER = ${bundleId};`)
    .replace(/MARKETING_VERSION = [^;]+;/g, `MARKETING_VERSION = ${pkg.version};`));
  const scheme = `${project}/xcshareddata/xcschemes/App.xcscheme`;
  copy(`${native}/${scheme}`, `ios/${scheme}`);
  copy("ios/debug.xcconfig", "debug.xcconfig");
  copy(`${native}/App/Info.plist`, "ios/App/Info.plist");
  if (mode === "3") return;

  for (const file of [
    "App/AppDelegate.swift", "App/SceneDelegate.swift", "App/StudyAI.swift", "App/BankSync.swift", "App/Base.lproj", "App/Assets.xcassets",
    "App/PrivacyInfo.xcprivacy", "App/config.xml", "App/public", "CapApp-SPM/Sources",
  ]) copy(`${native}/${file}`, `ios/${file}`);
  const config = json(`${native}/App/capacitor.config.json`);
  if (config.loggingBehavior !== "none" || !pbx.includes("StudyAI.swift in Sources") ||
      !read(`${native}/App/SceneDelegate.swift`).includes("StudyViewController()") ||
      !pbx.includes("BankSync.swift in Sources") ||
      !read(`${native}/App/StudyAI.swift`).includes("registerPluginInstance(BankSyncPlugin())") ||
      !read(`${native}/App/StudyAI.swift`).includes("registerPluginInstance(StudyAIPlugin())")) {
    throw new Error("请检查 AI 原生插件的注册和日志设置，重新同步 iOS 工程。");
  }
  if (config.server?.url) throw new Error("打包前请关闭 Capacitor 的远程开发服务器。");
  write("ios/App/capacitor.config.json", { ...config, appId: bundleId });

  const swift = read(`${native}/CapApp-SPM/Package.swift`)
    .replaceAll('"../../../node_modules/', '"../../node_modules/');
  const plugins = [...swift.matchAll(/path: "\.\.\/\.\.\/node_modules\/([^"]+)"/g)];
  if (!plugins.length || plugins.length !== (swift.match(/path: "/g) ?? []).length) {
    throw new Error("无法解析 Swift 插件路径，请检查 CapApp-SPM/Package.swift。");
  }
  for (const [, name] of plugins) {
    if (!pkg.dependencies[name] || !existsSync(join(mobile, "node_modules", name, "Package.swift"))) {
      throw new Error(`缺少 Swift 插件 ${name}，请在 apps/mobile 运行 npm ci 后重试。`);
    }
  }
  write("ios/CapApp-SPM/Package.swift", swift);
  const html = read(`${native}/App/public/index.html`);
  const assets = [...html.matchAll(/(?:src|href)="\/([^"]+)"/g)];
  if (!assets.some(([, file]) => file.endsWith(".js")) ||
      assets.some(([, file]) => !existsSync(join(destination, "ios/App/public", file)))) {
    throw new Error("离线页面资源不完整。");
  }
  console.log(`已准备离线页面、题库同步和 AI 解析插件、${plugins.length} 个 Swift 依赖和 App 的 Release 构建配置。`);
}

try {
  stage(...process.argv.slice(2));
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
