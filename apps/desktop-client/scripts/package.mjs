import { packager } from '@electron/packager';
import { execFileSync } from 'node:child_process';
import { cp, mkdir, readFile, rm, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { DEFAULT_FALLBACK_URLS } from '../src/defaults.mjs';

const appRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const repoRoot = path.resolve(appRoot, '../..');

function systemTar() {
  if (process.platform === 'win32') {
    const sysRoot = process.env.SystemRoot || 'C:\\Windows';
    return path.join(sysRoot, 'System32', 'tar.exe');
  }
  return 'tar';
}

function fileVersion(version) {
  const match = version.match(/^\d+\.\d+\.\d+/)?.[0] ?? '1.0.0';
  return `${match}.0`;
}

async function resolveCoreVersion() {
  try {
    const text = await readFile(path.join(repoRoot, 'deeptutor', '__version__.py'), 'utf8');
    const match = text.match(/__version__\s*=\s*['"]([^'"]+)['"]/);
    if (match) return match[1];
  } catch {
    /* fallback to package.json */
  }
  const pkg = JSON.parse(await readFile(path.join(appRoot, 'package.json'), 'utf8'));
  return pkg.version || '1.0.0';
}

async function main() {
  const version = await resolveCoreVersion();
  const pkg = JSON.parse(await readFile(path.join(appRoot, 'package.json'), 'utf8'));
  const stageDir = path.join(appRoot, '.stage', 'app');
  const outDir = path.join(appRoot, 'out');

  await rm(stageDir, { recursive: true, force: true });
  await mkdir(stageDir, { recursive: true });
  await mkdir(outDir, { recursive: true });

  for (const item of ['src', 'assets', 'README.md']) {
    await cp(path.join(appRoot, item), path.join(stageDir, item), { recursive: true });
  }
  try {
    await cp(path.join(repoRoot, 'LICENSE'), path.join(stageDir, 'LICENSE'));
  } catch {
    /* optional */
  }

  const runtimePkg = {
    name: pkg.name,
    productName: pkg.productName,
    version,
    private: true,
    description: pkg.description,
    license: pkg.license,
    type: pkg.type,
    main: pkg.main,
  };
  await writeFile(path.join(stageDir, 'package.json'), JSON.stringify(runtimePkg, null, 2) + '\n');

  const platform = process.platform;
  const arch = process.arch;
  const icon =
    platform === 'win32'
      ? path.join(appRoot, 'assets', 'icon.ico')
      : platform === 'darwin'
        ? path.join(appRoot, 'assets', 'icon.icns')
        : undefined;

  console.log(`Packaging DeepTutor Remote Client v${version} for ${platform}-${arch} ...`);
  const [builtDir] = await packager({
    name: 'DeepTutor',
    appBundleId: 'org.deeptutor.remote-desktop',
    dir: stageDir,
    out: outDir,
    overwrite: true,
    asar: false,
    prune: false,
    platform,
    arch,
    appVersion: version,
    buildVersion: fileVersion(version),
    electronVersion: pkg.devDependencies.electron,
    ...(icon ? { icon } : {}),
    appCopyright: 'Copyright HKUDS. Licensed under Apache-2.0.',
    ...(platform === 'win32'
      ? {
          win32metadata: {
            CompanyName: 'HKUDS',
            ProductName: 'DeepTutor',
            FileDescription: 'DeepTutor Remote Desktop Client',
            InternalName: 'DeepTutor',
            OriginalFilename: 'DeepTutor.exe',
            'requested-execution-level': 'asInvoker',
          },
        }
      : {}),
  });

  // Ship a sample server.example.json next to DeepTutor.exe for optional pre-seeded deployments.
  await writeFile(
    path.join(builtDir, 'server.example.json'),
    JSON.stringify(
      {
        schemaVersion: 1,
        mode: 'auto',
        customUrl: DEFAULT_FALLBACK_URLS[0],
        fallbackUrls: DEFAULT_FALLBACK_URLS,
      },
      null,
      2,
    ) + '\n',
  );

  const osTag = platform === 'win32' ? 'Windows' : platform === 'darwin' ? 'MacOS' : platform;
  const zipPath = path.join(outDir, `DeepTutor-${osTag}-${arch}-v${version}-Portable.zip`);
  await rm(zipPath, { force: true });

  execFileSync(
    systemTar(),
    ['--format', 'zip', '-cf', zipPath, '-C', path.dirname(builtDir), path.basename(builtDir)],
    { stdio: 'inherit' },
  );

  console.log('\nBuild complete:');
  console.log(`  Portable folder : ${builtDir}`);
  console.log(`  Portable archive: ${zipPath}`);
}

main().catch(err => {
  console.error(err);
  process.exit(1);
});
